<script setup lang="ts">
/**
 * 「系统与后端设置」面板。
 * 把此前完全没有 UI 入口的东西全部可视化：
 *   - 后端连接状态（端口 / PID / TCP 可达性 / 运行时长）
 *   - 后端生命周期操作（重连 / 重启 / 停止 / 打开数据目录与日志）
 *   - backend.log 实时查看
 *   - 模型服务配置（探测模型列表 + 连通性自检 + 端点一键修正）
 *   - 一键诊断：把「后端连接断开」这类黑盒问题变成可读结论
 */
import { ref, computed, watch, onMounted, onUnmounted } from 'vue';
import {
  getSystemInfo,
  getLogs,
  openPath,
  shutdownBackend,
  fetchModels,
  checkLlm,
  type SystemInfo,
  type ModelListResult,
  type LlmCheckResult,
} from '../api/system';
import { fetchBackendInfo, invokeRestartBackend, type BackendInfo } from '../api/backend';
import { apiFetch } from '../api/client';

const props = defineProps<{
  port: number | null;
  connected: boolean;
  model: string;
  apiUrl: string;
  apiKey: string;
  proxy: string;
  sslVerify: boolean;
  contextWindow: number;
}>();
const emit = defineEmits<{
  (e: 'close'): void;
  (
    e: 'apply-model',
    v: { model: string; apiUrl: string; apiKey: string; proxy: string; sslVerify: boolean },
  ): void;
  (e: 'apply-context', v: number): void;
  (e: 'reconnect'): void;
}>();

type Tab = 'backend' | 'logs' | 'model' | 'diagnose';
const tab = ref<Tab>('backend');

// ---------- 状态 ----------
const info = ref<SystemInfo | null>(null);
const native = ref<BackendInfo | null>(null);
const busy = ref('');
const notice = ref<{ kind: 'ok' | 'err' | 'info'; text: string } | null>(null);
const infoErr = ref('');
let sayTimer: number | null = null;

const tabRef = ref<Tab>('backend');

// ---------- 日志 ----------
const logLines = ref<string[]>([]);
const logPath = ref('');
const logTotal = ref(0);
const logOffset = ref(0);
const logAutoScroll = ref(true);
const logPaused = ref(false);
const logFilter = ref('');
const logBoxRef = ref<HTMLElement | null>(null);
let logTimer: number | null = null;
let infoTimer: number | null = null;

const filteredLogs = computed(() => {
  const f = logFilter.value.trim().toLowerCase();
  const lines = f
    ? logLines.value.filter((l) => l.toLowerCase().includes(f))
    : logLines.value;
  // R2-05：渲染只取最新 300 行（此前上限 1500，长日志整表渲染卡顿）
  return lines.slice(-300);
});

const uptimeText = computed(() => {
  const s = info.value?.uptime_sec ?? 0;
  if (s < 60) return `${Math.round(s)} 秒`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} 分 ${Math.round(s % 60)} 秒`;
  return `${Math.floor(m / 60)} 小时 ${m % 60} 分`;
});

const connectionLabel = computed(() => {
  // 先判 connected：否则首次读取后端信息的那几帧里会显示红点「未连接」，
  // 尽管事件流其实已经在线，容易让人误以为出故障。
  if (props.connected) {
    return { ok: true, text: info.value ? '已连接（事件流在线）' : '已连接（读取后端信息中）' };
  }
  return { ok: false, text: '事件流断开（正在自动重连）' };
});

// ---------- 工具 ----------
function say(kind: 'ok' | 'err' | 'info', text: string) {
  notice.value = { kind, text };
  if (sayTimer !== null) clearTimeout(sayTimer);
  if (kind === 'ok') {
    sayTimer = window.setTimeout(() => {
      if (notice.value?.text === text) notice.value = null;
      sayTimer = null;
    }, 4000);
  }
}
async function withBusy(key: string, fn: () => Promise<void>) {
  busy.value = key;
  try {
    await fn();
  } catch (e: any) {
    say('err', e?.message || String(e));
  } finally {
    busy.value = '';
  }
}
function requirePort(): number {
  if (!props.port) throw new Error('后端端口未知，无法请求。请先重启后端。');
  return props.port;
}

// ---------- 后端信息 ----------
async function refreshInfo() {
  try {
    infoErr.value = '';
    native.value = await fetchBackendInfo();
    if (props.port) info.value = await getSystemInfo(props.port);
  } catch (e: any) {
    infoErr.value = e?.message || String(e);
  }
}

// ---------- 操作 ----------
async function doReconnect() {
  await withBusy('reconnect', async () => {
    say('info', '正在重新握手…');
    emit('reconnect');
    await refreshInfo();
    say('ok', '已触发重连，后台会自动重试直到成功');
  });
}

async function doRestart() {
  await withBusy('restart', async () => {
    say('info', '正在重启后端…');
    await invokeRestartBackend();
    say('ok', '重启指令已发出，等待新进程写入端口文件…');
    emit('reconnect');
    // 新进程起来要一点时间，轮询几次让 UI 自动跟上
    // R3 P4-07：旧判定 `reachable || info.value` 中 info 是旧
    // 进程的残留状态，新进程没起来也算「已重启」；且循环
    // 超时后仍无条件报成功——假报成功会掩盖真实启动失败。
    let back = false;
    for (let i = 0; i < 12; i++) {
      await new Promise((r) => setTimeout(r, 1000));
      await refreshInfo();
      if (native.value?.reachable) {
        back = true;
        break;
      }
    }
    if (back) {
      say('ok', '后端已重启');
    } else {
      say('err', '等待超时：后端未在 12 秒内重新就绪，请查看日志确认新进程状态');
    }
  });
}

async function doShutdown() {
  await withBusy('stop', async () => {
    if (
      info.value?.pipeline_running &&
      !window.confirm('流水线正在运行，强制停止后端会中断本次任务。继续？')
    )
      return;
    await shutdownBackend(requirePort(), true);
    say('ok', '后端已停止。点击「重新连接」或「重启后端」恢复。');
    await refreshInfo();
  });
}

async function doOpen(target: 'app_dir' | 'logs_dir' | 'log_file') {
  await withBusy(`open_${target}`, async () => {
    await openPath(requirePort(), target);
    say('ok', '已在文件管理器中打开');
  });
}

// ---------- 日志 ----------
async function loadLogs(full = false) {
  if (logPaused.value) return;
  try {
    const r = await getLogs(requirePort(), full ? 0 : logOffset.value, full ? 500 : 200);
    logPath.value = r.path;
    logTotal.value = r.total;
    if (full) {
      logLines.value = r.lines;
      logOffset.value = r.offset;
    } else if (r.lines.length) {
      logLines.value = [...logLines.value, ...r.lines];
      logOffset.value = r.offset;
      if (logLines.value.length > 2000) logLines.value = logLines.value.slice(-1500);
    }
    if (logAutoScroll.value) {
      requestAnimationFrame(() => {
        const el = logBoxRef.value;
        if (el) el.scrollTop = el.scrollHeight;
      });
    }
  } catch (e: any) {
    logLines.value = [...logLines.value, `[读取日志失败] ${e?.message || e}`];
    // 后端挂掉时本分支每 3s 追加一行，不封顶会把内存和 DOM 拖垮。
    if (logLines.value.length > 2000) logLines.value = logLines.value.slice(-1500);
  }
}
function clearLogView() {
  logLines.value = [];
  logOffset.value = 0;
  loadLogs(true);
}
async function copyLogs() {
  try {
    await navigator.clipboard.writeText(logLines.value.join('\n'));
    say('ok', `已复制 ${logLines.value.length} 行`);
  } catch (e: any) {
    say('err', `复制失败：${e?.message || e}`);
  }
}

// ---------- 模型配置 ----------
const mApiUrl = ref(props.apiUrl);
const mApiKey = ref(props.apiKey);
const mModel = ref(props.model);
const mProxy = ref(props.proxy);
const mSslVerify = ref(props.sslVerify);
// 父组件可能在面板打开期间改模型配置；不 watch 就会显示旧值，
// 再点「应用到运行配置」就把旧值写回去。
watch(
  () => [props.apiUrl, props.apiKey, props.model, props.proxy, props.sslVerify] as const,
  ([u, k, m, p, s]) => {
    mApiUrl.value = u;
    mApiKey.value = k;
    mModel.value = m;
    mProxy.value = p;
    mSslVerify.value = s;
  },
);
const models = ref<string[]>([]);
const modelsErr = ref('');
const modelsEndpoint = ref('');
const probing = ref(false);
const llmCheck = ref<LlmCheckResult | null>(null);

/** LM Studio / Ollama / OpenAI 兼容端的常见形态，一键填入省得手敲 */
const ENDPOINT_PRESETS: { label: string; url: string; hint: string }[] = [
  {
    label: 'LM Studio',
    url: 'http://127.0.0.1:1234/v1/chat/completions',
    hint: '本机 LM Studio 默认端口 1234',
  },
  {
    label: 'Ollama',
    url: 'http://127.0.0.1:11434/v1/chat/completions',
    hint: '本机 Ollama 默认端口 11434',
  },
  {
    label: 'OpenAI 兼容',
    url: 'https://api.example.com/v1/chat/completions',
    hint: '云端 OpenAI 兼容服务',
  },
];

async function probeModels() {
  await withBusy('probe', async () => {
    modelsErr.value = '';
    llmCheck.value = null;
    probing.value = true;
    try {
      const r: ModelListResult = await fetchModels(requirePort(), mApiUrl.value, mApiKey.value);
      models.value = r.models;
      modelsEndpoint.value = r.endpoint || '';
      if (r.ok) {
        if (r.models.length && !r.models.includes(mModel.value)) mModel.value = r.models[0];
        say('ok', `探测到 ${r.models.length} 个模型（${r.endpoint}）`);
      } else {
        modelsErr.value = (r.errors || []).join('；') || '未找到模型列表';
        say('err', '模型探测失败');
      }
    } finally {
      probing.value = false;
    }
  });
}

async function runLlmCheck() {
  await withBusy('check', async () => {
    llmCheck.value = await checkLlm(requirePort(), {
      api_url: mApiUrl.value,
      model: mModel.value,
      api_key: mApiKey.value,
      proxy: mProxy.value,
      ssl_verify: mSslVerify.value,
    });
  });
}

/** 探测到的窗口比用户填的小 —— 这是最容易踩的坑：程序按大窗口切批，模型实际放不下。 */
const ctxTooLarge = computed(
  () =>
    !!llmCheck.value?.ok &&
    !!llmCheck.value.context_limit &&
    props.contextWindow > (llmCheck.value.context_limit as number),
);

function applyDetectedContext() {
  const n = llmCheck.value?.context_limit;
  if (!n) return;
  emit('apply-context', n);
  say('ok', `已把「上下文」改为实测值 ${n}`);
}

function applyModel() {
  emit('apply-model', {
    model: mModel.value.trim(),
    apiUrl: mApiUrl.value.trim(),
    apiKey: mApiKey.value,
    proxy: mProxy.value.trim(),
    sslVerify: mSslVerify.value,
  });
  say('ok', '已应用到运行配置');
}

/** 把误填的 /models 列表端点纠正为 /chat/completions 对话端点 */
function fixEndpoint() {
  const u = mApiUrl.value.trim().replace(/\/+$/, '');
  if (!u.endsWith('/models')) {
    say('info', '当前 URL 已经是对话端点，无需修正');
    return;
  }
  mApiUrl.value = u.replace(/\/models$/, '/chat/completions');
  say('ok', `已修正为对话端点：${mApiUrl.value}`);
}

// ---------- 诊断 ----------
interface DiagItem {
  name: string;
  ok: boolean;
  detail: string;
}
const diag = ref<DiagItem[]>([]);
const diagnosing = ref(false);

async function runDiagnose() {
  diagnosing.value = true;
  diag.value = [];
  const add = (name: string, ok: boolean, detail: string) => diag.value.push({ name, ok, detail });
  try {
    // 1. 原生侧（端口文件 + TCP 探测）
    const bi = await fetchBackendInfo();
    native.value = bi;
    if (bi?.port) add('端口文件', true, `port=${bi.port} pid=${bi.pid}`);
    else add('端口文件', false, '未找到 port.json（后端可能未启动）');
    if (bi)
      add(
        'TCP 探测',
        bi.reachable,
        bi.reachable ? `127.0.0.1:${bi.port} 可连接` : '端口文件存在但连不上（孤儿进程或进程已死）',
      );

    // 2. HTTP 健康检查
    if (props.port) {
      try {
        // 必须走 apiFetch：release 下后端要求 X-TextForge-Token，
        // 裸 fetch 会拿到 401，把「后端正常」误报成不健康。
        const r = await apiFetch(`http://127.0.0.1:${props.port}/api/health`);
        add('/api/health', r.ok, `HTTP ${r.status}`);
      } catch (e: any) {
        add('/api/health', false, e?.message || String(e));
      }
      // 3. 系统信息接口
      try {
        const si = await getSystemInfo(props.port);
        info.value = si;
        add('/api/system/info', true, `v${si.version} 运行 ${si.uptime_sec}s`);
      } catch (e: any) {
        add('/api/system/info', false, e?.message || String(e));
      }
      // 4. 日志可读
      try {
        const lg = await getLogs(props.port, 0, 50);
        add(
          'backend.log',
          lg.exists,
          lg.exists ? `${lg.total} 行，${((lg.size || 0) / 1024) | 0} KB` : '日志文件不存在',
        );
      } catch (e: any) {
        add('backend.log', false, e?.message || String(e));
      }
      // 5. 模型端点
      try {
        const r = await fetchModels(
          props.port,
          mApiUrl.value || props.apiUrl,
          mApiKey.value || props.apiKey,
        );
        add(
          '模型端点',
          r.ok,
          r.ok ? `${r.models.length} 个模型 @ ${r.endpoint}` : (r.errors || []).join('；'),
        );
      } catch (e: any) {
        add('模型端点', false, e?.message || String(e));
      }
    }
    add(
      '事件流 SSE',
      props.connected,
      props.connected ? '流在线' : '断开中（会自动重连；后端心跳 15s）',
    );
  } catch (e: any) {
    // 没有 catch 时，任何未来新增的未捕获 await 都会变成 unhandled rejection
    say('err', `诊断中断：${e?.message || e}`);
  } finally {
    diagnosing.value = false;
  }
}

// ---------- 生命周期 ----------
watch(tab, (t) => {
  tabRef.value = t;
  if (t === 'logs' && !logLines.value.length) loadLogs(true);
});

onMounted(() => {
  refreshInfo();
  infoTimer = window.setInterval(refreshInfo, 5000);
  logTimer = window.setInterval(() => {
    if (tabRef.value === 'logs' && !logPaused.value) loadLogs(false);
  }, 3000);
});

onUnmounted(() => {
  if (infoTimer !== null) clearInterval(infoTimer);
  if (logTimer !== null) clearInterval(logTimer);
  if (sayTimer !== null) clearTimeout(sayTimer);
});

// 可关闭弹窗：Escape 关闭 + 打开即聚焦（键盘/读屏可用性）。
const root = ref<HTMLElement | null>(null);
function onKey(e: KeyboardEvent) {
  if (e.key === 'Escape') emit('close');
}
onMounted(() => {
  window.addEventListener('keydown', onKey);
  root.value?.focus();
});
onUnmounted(() => window.removeEventListener('keydown', onKey));
</script>

<template>
  <div class="modal-mask" @click.self="emit('close')">
    <div
      ref="root"
      class="modal modal-wide"
      role="dialog"
      aria-modal="true"
      aria-label="系统与后端设置"
      tabindex="-1"
    >
      <div class="head">
        <h3>系统与后端设置</h3>
        <button type="button" class="x" aria-label="关闭设置" @click="emit('close')">×</button>
      </div>

      <nav class="tabs">
        <button :class="{ on: tab === 'backend' }" @click="tab = 'backend'">后端服务</button>
        <button :class="{ on: tab === 'logs' }" @click="tab = 'logs'">运行日志</button>
        <button :class="{ on: tab === 'model' }" @click="tab = 'model'">模型服务</button>
        <button :class="{ on: tab === 'diagnose' }" @click="tab = 'diagnose'">一键诊断</button>
      </nav>

      <div v-if="notice" class="notice" :class="notice.kind">{{ notice.text }}</div>

      <!-- ============ 后端服务 ============ -->
      <div v-show="tab === 'backend'" class="body">
        <div class="status-card" :class="connectionLabel.ok ? 'ok' : 'bad'">
          <span class="big-dot"></span>
          <div>
            <div class="status-title">{{ connectionLabel.text }}</div>
            <div class="status-sub">
              <template v-if="info">
                v{{ info.version }} · 端口 <b>{{ info.port || '?' }}</b> · PID
                <b>{{ info.pid }}</b> · 已运行 {{ uptimeText }} · Python {{ info.python }} ·
                {{ info.platform }}
              </template>
              <template v-else-if="native">
                端口 <b>{{ native.port || '?' }}</b> · PID <b>{{ native.pid || '?' }}</b> · TCP
                {{ native.reachable ? '可达' : '不可达' }} ·
                {{ native.debug ? '开发模式' : '发布模式' }}
              </template>
              <template v-else>正在读取后端信息…</template>
            </div>
          </div>
        </div>
        <p v-if="infoErr" class="hint err">读取后端信息失败：{{ infoErr }}</p>

        <div class="btn-row">
          <button :disabled="!!busy" @click="doReconnect">重新连接</button>
          <button class="primary" :disabled="!!busy" @click="doRestart">
            {{ busy === 'restart' ? '重启中…' : '重启后端' }}
          </button>
          <button class="danger" :disabled="!!busy" @click="doShutdown">停止后端</button>
          <span class="spacer"></span>
          <button class="ghost" :disabled="!!busy" @click="doOpen('app_dir')">打开数据目录</button>
          <button class="ghost" :disabled="!!busy" @click="doOpen('logs_dir')">打开日志目录</button>
        </div>

        <details class="block">
          <summary>后端文件位置</summary>
          <table class="kv">
            <tbody>
              <tr>
                <th>数据目录</th>
                <td>{{ info?.app_dir || native?.app_dir || '—' }}</td>
              </tr>
              <tr>
                <th>端口文件</th>
                <td>{{ info?.port_file || native?.port_file || '—' }}</td>
              </tr>
              <tr>
                <th>日志文件</th>
                <td>{{ info?.log_path || native?.log_path || '—' }}</td>
              </tr>
              <tr>
                <th>运行模式</th>
                <td>{{ info?.debug ? '开发（TEXTFORGE_DEBUG=1）' : '发布（sidecar）' }}</td>
              </tr>
              <tr>
                <th>解释器</th>
                <td>{{ info?.executable || '—' }}</td>
              </tr>
              <tr>
                <th>当前 run</th>
                <td>
                  {{ info?.run_id || '（无）' }} · 订阅者
                  {{ Object.keys(info?.subscribers || {}).length }}
                </td>
              </tr>
            </tbody>
          </table>
        </details>
      </div>

      <!-- ============ 运行日志 ============ -->
      <div v-show="tab === 'logs'" class="body">
        <div class="btn-row">
          <button class="ghost" @click="loadLogs(true)">重新加载</button>
          <button class="ghost" @click="clearLogView">清空视图</button>
          <button class="ghost" @click="copyLogs">复制全部</button>
          <label class="chk"><input type="checkbox" v-model="logAutoScroll" /> 自动滚动</label>
          <label class="chk"><input type="checkbox" v-model="logPaused" /> 暂停</label>
          <input class="filter" v-model="logFilter" aria-label="过滤日志" placeholder="过滤…" />
        </div>
        <div class="log-path">
          {{ logPath || 'backend.log' }} · 已显示 {{ filteredLogs.length }}/{{ logTotal }} 行
          <!-- R3 P4-09：内存保留上限触发时明示截断，不再静默丢弃 -->
          <span v-if="logLines.length >= 1500">
            · 视图仅保留最近 {{ logLines.length }} 行，更早日志已截断（完整内容见日志文件）
          </span>
          <span v-else-if="filteredLogs.length < logLines.length">
            · 视图渲染最近 300 行（共保留 {{ logLines.length }} 行）
          </span>
        </div>
        <div class="log-view" ref="logBoxRef">
          <div v-if="!filteredLogs.length" class="log-empty">暂无日志</div>
          <div v-for="(l, i) in filteredLogs" :key="i" class="log-row">{{ l }}</div>
        </div>
      </div>

      <!-- ============ 模型服务 ============ -->
      <div v-show="tab === 'model'" class="body">
        <div class="field">
          <label>API URL（对话端点）</label>
          <input v-model="mApiUrl" placeholder="http://127.0.0.1:1234/v1/chat/completions" />
          <p class="hint">
            必须是 <code>.../chat/completions</code>。若填成了
            <code>/models</code> 列表端点，点「修正端点」。
          </p>
          <div class="btn-row">
            <button
              class="ghost"
              v-for="p in ENDPOINT_PRESETS"
              :key="p.label"
              :title="p.hint"
              @click="mApiUrl = p.url"
            >
              {{ p.label }}
            </button>
            <button class="ghost" @click="fixEndpoint">修正端点</button>
          </div>
        </div>

        <div class="field">
          <label>API Key</label>
          <input
            v-model="mApiKey"
            type="password"
            placeholder="可选，本地服务一般留空；仅存内存不落盘"
          />
        </div>

        <div class="btn-row">
          <button class="primary" :disabled="!!busy || !mApiUrl" @click="probeModels">
            {{ busy === 'probe' ? '探测中…' : '拉取模型列表' }}
          </button>
          <span v-if="modelsEndpoint" class="hint inline">来自 {{ modelsEndpoint }}</span>
        </div>
        <p v-if="modelsErr" class="hint err">探测失败：{{ modelsErr }}</p>

        <div class="field" v-if="models.length">
          <label>模型名</label>
          <select v-model="mModel">
            <option v-for="mname in models" :key="mname" :value="mname">{{ mname }}</option>
          </select>
        </div>
        <div class="field" v-else>
          <label>模型名</label>
          <input v-model="mModel" placeholder="如 qwen3-8b / gpt-4o" />
          <p class="hint">拉取列表后可下拉选择，避免手打模型名出错。</p>
        </div>

        <div class="field">
          <label>代理</label>
          <input v-model="mProxy" placeholder="可选，如 http://127.0.0.1:7890" />
          <label class="chk"><input type="checkbox" v-model="mSslVerify" /> 校验 HTTPS 证书</label>
        </div>

        <div class="btn-row">
          <button :disabled="!!busy || !mModel" @click="runLlmCheck">
            {{ busy === 'check' ? '测试中…' : '测试连通性' }}
          </button>
          <button class="primary" @click="applyModel">应用到运行配置</button>
        </div>
        <p v-if="llmCheck" class="hint" :class="llmCheck.ok ? 'ok' : 'err'">
          <template v-if="llmCheck.ok"
            >连通正常 · {{ llmCheck.elapsed_ms }}ms · 回包「{{ llmCheck.reply }}」</template
          >
          <template v-else>失败 · {{ llmCheck.error }}</template>
        </p>
        <p
          v-if="llmCheck?.ok && llmCheck.context_limit"
          class="hint"
          :class="ctxTooLarge ? 'err' : 'ok'"
        >
          实测模型上下文：<b>{{ llmCheck.context_limit }}</b> token
          <template v-if="llmCheck.context_source">（来源 {{ llmCheck.context_source }}）</template>
          <template v-if="ctxTooLarge">
            · 你设置的是 {{ contextWindow }}，比实测大 —— 程序会按实测自动缩小批次，
            但建议直接改成实测值以获得更准确的批次划分。
            <button class="ghost" @click="applyDetectedContext">
              套用 {{ llmCheck.context_limit }}
            </button>
          </template>
        </p>
      </div>

      <!-- ============ 一键诊断 ============ -->
      <div v-show="tab === 'diagnose'" class="body">
        <div class="btn-row">
          <button class="primary" :disabled="diagnosing" @click="runDiagnose">
            {{ diagnosing ? '诊断中…' : '开始诊断' }}
          </button>
          <span class="hint inline">逐项检查端口、SSE、日志与模型端点</span>
        </div>
        <div v-if="!diag.length && !diagnosing" class="log-empty">点「开始诊断」查看逐项结果</div>
        <table v-else class="kv diag">
          <tbody>
            <tr v-for="(d, i) in diag" :key="i">
              <th><span class="mini-dot" :class="d.ok ? 'ok' : 'err'"></span>{{ d.name }}</th>
              <td :class="d.ok ? 'ok-txt' : 'err-txt'">{{ d.detail }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>

<style scoped>
.modal-mask {
  position: fixed;
  inset: 0;
  background: var(--tf-mask-bg);
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 200;
}
.modal {
  background: var(--tf-surface);
  color: var(--tf-ink);
  border: 1px solid var(--tf-border-strong);
  border-radius: var(--tf-radius-lg);
  padding: 0;
  width: 780px;
  max-width: 94vw;
  max-height: 88vh;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  box-shadow: var(--tf-shadow-modal);
}
.head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 15px 22px;
  border-bottom: 1px solid var(--tf-border);
  background: var(--tf-surface-2);
}
.head h3 {
  margin: 0;
  font-family: var(--tf-font-serif);
  font-size: 16px;
  font-weight: 600;
  color: var(--tf-ink);
}
.x {
  background: transparent;
  border: 1px solid transparent;
  border-radius: var(--tf-radius-xs);
  font-size: 20px;
  cursor: pointer;
  color: var(--tf-ink-muted);
  width: 28px;
  height: 28px;
  line-height: 1;
}
.x:hover {
  background: var(--tf-surface-hover);
  color: var(--tf-ink);
}
.tabs {
  display: flex;
  gap: 4px;
  padding: 8px 22px 0;
  border-bottom: 1px solid var(--tf-border);
  background: var(--tf-surface);
}
.tabs button {
  padding: 8px 16px;
  border: none;
  background: transparent;
  cursor: pointer;
  font-size: 13px;
  color: var(--tf-ink-muted);
  border-bottom: 2px solid transparent;
  transition:
    color 0.15s var(--tf-ease),
    border-color 0.15s var(--tf-ease);
}
.tabs button:hover {
  color: var(--tf-ink);
}
.tabs button.on {
  color: var(--tf-brand);
  border-bottom-color: var(--tf-brand);
  font-weight: 600;
}
.body {
  padding: 18px 22px 22px;
  overflow-y: auto;
  flex: 1;
}

.notice {
  margin: 12px 22px 0;
  padding: 8px 14px;
  border-radius: var(--tf-radius-sm);
  font-size: 12.5px;
  border: 1px solid transparent;
}
.notice.ok {
  background: var(--tf-ok-bg);
  border-color: var(--tf-ok-border);
  color: var(--tf-ok);
}
.notice.err {
  background: var(--tf-danger-bg);
  border-color: var(--tf-danger-border);
  color: var(--tf-danger);
}
.notice.info {
  background: var(--tf-brand-soft);
  border-color: var(--tf-brand-border);
  color: var(--tf-brand);
}

.status-card {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 16px;
  border-radius: var(--tf-radius-md);
  margin-bottom: 14px;
  border: 1px solid;
}
.status-card.ok {
  background: var(--tf-ok-bg);
  border-color: var(--tf-ok-border);
}
.status-card.bad {
  background: var(--tf-danger-bg);
  border-color: var(--tf-danger-border);
}
.big-dot {
  width: 11px;
  height: 11px;
  border-radius: 50%;
  flex: 0 0 auto;
}
.status-card.ok .big-dot {
  background: var(--tf-ok);
}
.status-card.bad .big-dot {
  background: var(--tf-danger);
}
.status-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--tf-ink);
}
.status-sub {
  font-size: 12px;
  color: var(--tf-ink-secondary);
  margin-top: 2px;
  font-variant-numeric: tabular-nums;
}

.btn-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
}
.btn-row .spacer {
  flex: 1;
}
.btn-row button {
  padding: 6px 14px;
  border: 1px solid var(--tf-border-strong);
  background: var(--tf-surface-elevated);
  color: var(--tf-ink);
  border-radius: var(--tf-radius-sm);
  cursor: pointer;
  font-size: 13px;
  transition:
    background 0.15s var(--tf-ease),
    border-color 0.15s var(--tf-ease);
}
.btn-row button:hover:not(:disabled) {
  background: var(--tf-surface-hover);
}
.btn-row button:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.btn-row button.primary {
  background: var(--tf-brand);
  border-color: var(--tf-brand);
  color: var(--tf-ink-on-brand);
}
.btn-row button.primary:hover:not(:disabled) {
  background: var(--tf-brand-hover);
  border-color: var(--tf-brand-hover);
}
.btn-row button.danger {
  color: var(--tf-danger);
  border-color: var(--tf-danger-border);
  background: var(--tf-danger-bg);
}
.btn-row button.danger:hover:not(:disabled) {
  background: var(--tf-danger);
  border-color: var(--tf-danger);
  color: #fff;
}
.btn-row button.ghost {
  background: transparent;
  border-color: var(--tf-border-strong);
  color: var(--tf-ink-secondary);
}
.btn-row button.ghost:hover:not(:disabled) {
  background: var(--tf-surface-hover);
  color: var(--tf-ink);
}

.block {
  border: 1px solid var(--tf-border);
  background: var(--tf-surface-2);
  border-radius: var(--tf-radius-md);
  padding: 10px 14px;
}
.block summary {
  cursor: pointer;
  font-size: 13px;
  font-weight: 500;
  color: var(--tf-ink-secondary);
}

.kv {
  width: 100%;
  border-collapse: collapse;
  margin-top: 8px;
  font-size: 12px;
}
.kv th {
  text-align: left;
  font-weight: 500;
  color: var(--tf-ink-muted);
  width: 96px;
  vertical-align: top;
  padding: 4px 8px 4px 0;
  white-space: nowrap;
}
.kv td {
  color: var(--tf-ink);
  word-break: break-all;
  font-family: var(--tf-font-mono);
  font-variant-numeric: tabular-nums;
  padding: 4px 0;
}
.kv .ok-txt {
  color: var(--tf-ok);
}
.kv .err-txt {
  color: var(--tf-danger);
}
.diag th {
  width: 120px;
}
.mini-dot {
  display: inline-block;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  margin-right: 6px;
}
.mini-dot.ok {
  background: var(--tf-ok);
}
.mini-dot.err {
  background: var(--tf-danger);
}

.field {
  margin-bottom: 14px;
}
.field label {
  display: block;
  font-size: 13px;
  font-weight: 500;
  color: var(--tf-ink-secondary);
  margin-bottom: 5px;
}
.field input:not([type='checkbox']),
.field select {
  width: 100%;
  padding: 7px 11px;
  border: 1px solid var(--tf-border-strong);
  border-radius: var(--tf-radius-sm);
  background: var(--tf-surface-elevated);
  color: var(--tf-ink);
  font-size: 13px;
}
.field .chk {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-top: 7px;
  font-size: 12px;
}
.field .chk input {
  width: auto;
}
.filter {
  flex: 1;
  min-width: 120px;
  padding: 5px 10px;
  border: 1px solid var(--tf-border-strong);
  border-radius: var(--tf-radius-sm);
  background: var(--tf-surface-elevated);
  color: var(--tf-ink);
  font-size: 12px;
}
.chk {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  color: var(--tf-ink-secondary);
  cursor: pointer;
}
.chk input {
  width: auto;
}

.hint {
  font-size: 12px;
  color: var(--tf-ink-muted);
  margin: 4px 0 8px;
}
.hint code {
  font-family: var(--tf-font-mono);
  background: var(--tf-surface-2);
  padding: 1px 5px;
  border-radius: var(--tf-radius-xs);
}
.hint.inline {
  margin: 0;
}
.hint.err {
  color: var(--tf-danger);
}
.hint.ok {
  color: var(--tf-ok);
}

.log-path {
  font-size: 11px;
  color: var(--tf-ink-muted);
  margin-bottom: 6px;
  font-family: var(--tf-font-mono);
  font-variant-numeric: tabular-nums;
}
.log-view {
  height: 380px;
  overflow-y: auto;
  background: var(--tf-console-bg);
  color: var(--tf-console-ink);
  border: 1px solid var(--tf-border-strong);
  border-radius: var(--tf-radius-md);
  padding: 12px 14px;
  font-family: var(--tf-font-mono);
  font-size: 12px;
  line-height: 1.65;
}
.log-row {
  white-space: pre-wrap;
  word-break: break-all;
}
.log-empty {
  color: var(--tf-ink-muted);
  font-size: 12px;
  padding: 12px 0;
}
</style>
