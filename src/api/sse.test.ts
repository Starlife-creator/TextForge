/**
 * api/sse.ts 的单元测试（R3 P5-09 / P4-11）。
 *
 * SSE 层此前零测试：重连退避、重放、心跳看门狗全靠手测。
 * 这里以假 apiFetch + 假流式 reader 守三条不变式：
 * 事件解析（含心跳注释不触发 onEvent）、失败后按退避
 * 调度重连、done 后也要重连（服务端正常收尾不等于永久
 * 静默）。组件挂载级测试因缺 @vue/test-utils/DOM 环境
 * 记 R3 未落地清单。
 */
import { describe, expect, it, beforeAll, beforeEach, afterEach, vi } from 'vitest';

vi.mock('./client', () => ({ apiFetch: vi.fn() }));

import { apiFetch } from './client';
import { connectSSE, disconnectSSE } from './sse';

const encoder = new TextEncoder();

function streamResponse(chunks: string[]) {
  let i = 0;
  return {
    ok: true,
    status: 200,
    body: {
      getReader: () => ({
        read: async () =>
          i < chunks.length
            ? { done: false, value: encoder.encode(chunks[i++]) }
            : { done: true, value: undefined },
      }),
    },
  };
}

describe('api/sse', () => {
  beforeAll(() => {
    vi.stubGlobal('window', globalThis);
  });

  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    disconnectSSE();
    vi.useRealTimers();
  });

  it('解析事件流：具名事件、默认 message、心跳注释不触发', async () => {
    const events: Array<[string, any]> = [];
    const statuses: any[] = [];
    (apiFetch as any).mockResolvedValue(
      streamResponse([
        'event: run_start\ndata: {"run_id":"r1"}\n\n',
        ': heartbeat\n\n',
        'data: {"x":1}\n\n',
      ]),
    );
    await connectSSE(1234, {
      onEvent: (t, p) => events.push([t, p]),
      onStatus: (s) => statuses.push(s),
    });
    expect(events).toEqual([
      ['run_start', { run_id: 'r1' }],
      ['message', { x: 1 }],
    ]);
    expect(statuses[0]).toMatchObject({ connected: true, attempt: 0 });
    // 流正常收尾（done）后必须调度重连，不可永久静默
    expect(statuses[statuses.length - 1]).toMatchObject({
      connected: false,
      attempt: 1,
      retrying: true,
    });
  });

  it('HTTP 失败按退避调度重连并报告 detail', async () => {
    const statuses: any[] = [];
    (apiFetch as any).mockResolvedValue({ ok: false, status: 503, body: null });
    await connectSSE(1234, {
      onEvent: () => {},
      onStatus: (s) => statuses.push(s),
    });
    expect(statuses[statuses.length - 1]).toMatchObject({
      connected: false,
      attempt: 1,
      detail: 'HTTP 503',
      retrying: true,
    });
  });

  it('退避到点后自动重连并恢复 connected', async () => {
    vi.useFakeTimers();
    const statuses: any[] = [];
    (apiFetch as any)
      .mockResolvedValueOnce({ ok: false, status: 500, body: null })
      .mockResolvedValue(streamResponse([]));
    const p = connectSSE(1234, {
      onEvent: () => {},
      onStatus: (s) => statuses.push(s),
    });
    await p; // 第一发失败，调度 1s 后重连
    expect(statuses[statuses.length - 1]).toMatchObject({ attempt: 1, retrying: true });
    await vi.advanceTimersByTimeAsync(1000);
    expect(statuses).toContainEqual(
      expect.objectContaining({ connected: true, attempt: 0 }),
    );
  });

  it('坏 JSON 不触发 onEvent（解析失败被吞并记录）', async () => {
    const events: any[] = [];
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    (apiFetch as any).mockResolvedValue(
      streamResponse(['data: {not json}\n\n']),
    );
    await connectSSE(1234, { onEvent: (t, p) => events.push([t, p]) });
    expect(events).toEqual([]);
    expect(errSpy).toHaveBeenCalled();
  });
});
