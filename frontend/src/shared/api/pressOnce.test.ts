import { describe, expect, it, vi } from "vitest";
import { AxiosError, AxiosHeaders, type AxiosResponse, type InternalAxiosRequestConfig } from "axios";
import {
  PRESS_KEY_HEADER, isRunOnceStep, pathOf, pressOnceAdapter,
} from "./pressOnce";
import { describeError, isAlreadyDone } from "./errors";

const config = (url: string, data = "{}", method = "post"): InternalAxiosRequestConfig => ({
  url, method, data, headers: new AxiosHeaders(),
});

const ok = (cfg: InternalAxiosRequestConfig): AxiosResponse => ({
  data: { ok: true }, status: 200, statusText: "OK", headers: {}, config: cfg,
});

describe("which requests are stock steps", () => {
  it("knows each step, POST only, with or without a host or query", () => {
    expect(isRunOnceStep("post", "/api/warehouse/receipts/12/submit")).toBe(true);
    expect(isRunOnceStep("POST", "/api/warehouse/putaways/7/confirm?x=1")).toBe(true);
    expect(isRunOnceStep("post", "http://erp.local/api/indents/3/acknowledge")).toBe(true);
    expect(isRunOnceStep("put", "/api/warehouse/receipts/12/submit")).toBe(false);
    expect(isRunOnceStep("post", "/api/warehouse/receipts")).toBe(false);
    expect(isRunOnceStep("post", "/api/warehouse/receipts/12/submit/extra")).toBe(false);
  });

  it("reads the path out of any url", () => {
    expect(pathOf("/api/x?y=1#z")).toBe("/api/x");
    expect(pathOf("https://h/api/x?y=1")).toBe("/api/x");
  });
});

describe("pressOnceAdapter", () => {
  it("gives a stock step a press key, and leaves every other request alone", async () => {
    const send = vi.fn(async (cfg: InternalAxiosRequestConfig) => ok(cfg));
    const adapter = pressOnceAdapter(send, 0);

    const step = config("/api/warehouse/receipts/5/submit");
    await adapter(step);
    const other = config("/api/warehouse/receipts");
    await adapter(other);

    expect(String(step.headers.get(PRESS_KEY_HEADER))).toMatch(/^press-/);
    expect(other.headers.get(PRESS_KEY_HEADER)).toBeFalsy();
  });

  it("re-sends a press whose answer was lost ONCE, with the same key", async () => {
    const keys: string[] = [];
    const send = vi.fn(async (cfg: InternalAxiosRequestConfig) => {
      keys.push(String(cfg.headers.get(PRESS_KEY_HEADER)));
      if (keys.length === 1) throw new AxiosError("Network Error", "ERR_NETWORK", cfg);
      return ok(cfg);
    });

    const answer = await pressOnceAdapter(send, 0)(config("/api/warehouse/putaways/9/confirm"));

    expect(answer.status).toBe(200);
    expect(send).toHaveBeenCalledTimes(2);
    expect(keys[0]).toBe(keys[1]);
  });

  it("never re-sends a refusal — a refusal is an answer", async () => {
    const send = vi.fn(async (cfg: InternalAxiosRequestConfig) => {
      throw new AxiosError("Conflict", "ERR_BAD_REQUEST", cfg, undefined, {
        data: { error_code: "ALREADY_DONE" }, status: 409, statusText: "Conflict",
        headers: {}, config: cfg,
      });
    });

    await expect(pressOnceAdapter(send, 0)(config("/api/warehouse/receipts/1/submit")))
      .rejects.toBeTruthy();
    expect(send).toHaveBeenCalledTimes(1);
  });

  it("shares one request between two identical presses in flight", async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => { release = resolve; });
    const send = vi.fn(async (cfg: InternalAxiosRequestConfig) => { await gate; return ok(cfg); });
    const adapter = pressOnceAdapter(send, 0);

    const first = adapter(config("/api/warehouse/issues/4/issue", '{"a":1}'));
    const second = adapter(config("/api/warehouse/issues/4/issue", '{"a":1}'));
    release();

    expect(await first).toBe(await second);
    expect(send).toHaveBeenCalledTimes(1);
  });

  it("does not share different presses", async () => {
    const send = vi.fn(async (cfg: InternalAxiosRequestConfig) => ok(cfg));
    const adapter = pressOnceAdapter(send, 0);

    await Promise.all([
      adapter(config("/api/warehouse/issues/4/issue")),
      adapter(config("/api/warehouse/issues/5/issue")),
    ]);

    expect(send).toHaveBeenCalledTimes(2);
  });
});

describe("an 'already done' answer", () => {
  const refusal = () => {
    const cfg = config("/api/warehouse/receipts/1/submit");
    return new AxiosError("Conflict", "ERR_BAD_REQUEST", cfg, undefined, {
      data: {
        success: false, error_code: "ALREADY_DONE", title: "Already submitted",
        error: "REC0031 was already submitted by Ravi Kumar at 13 Dec 2026, 10:00:01 AM. "
          + "No QC sheet, putaway task or stock was raised again.",
      },
      status: 409, statusText: "Conflict", headers: {}, config: cfg,
    });
  };

  it("reads as information, in the server's words", () => {
    const notice = describeError(refusal());
    expect(notice.level).toBe("info");
    expect(notice.title).toBe("Already submitted");
    expect(notice.message).toContain("Ravi Kumar");
    expect(isAlreadyDone(refusal())).toBe(true);
  });
});
