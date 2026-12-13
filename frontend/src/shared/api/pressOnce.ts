/**
 * One press, one answer (2026-12-13).
 *
 * The stock steps — GRN Submit, QC Complete, Putaway Confirm, Issue from stock,
 * Acknowledge — must happen once however they are pressed. The server makes sure of
 * it (`backend/app/platform/settings/run_once.py`, `press_once.py`); this is the
 * browser's half, wired into the shared client (`client.ts`):
 *
 * 1. **Every press carries a key** (`Idempotency-Key`), fresh per press.
 * 2. **A press whose answer was lost is sent ONCE more, with the SAME key.** On a
 *    warehouse tablet on 4G the request can reach the server and the answer never
 *    come back. Re-sent with its key, the server either runs it (it never arrived) or
 *    hands back the answer it already gave — never runs it twice. Only when there was
 *    NO response at all: a refusal is an answer, and is never re-sent.
 * 3. **Two identical presses in flight are one request.** A double-click on a button
 *    that does not disable itself shares the first press's answer instead of racing
 *    it to the server.
 *
 * `RUN_ONCE_STEPS` is the server's `RUN_ONCE_PATHS`, word for word. A step added to
 * one and not the other still runs once (the server's row lock), it only loses the
 * re-send.
 */
import axios, {
  type AxiosAdapter, type AxiosError, type AxiosResponse, type InternalAxiosRequestConfig,
} from "axios";

export const PRESS_KEY_HEADER = "Idempotency-Key";

export const RUN_ONCE_STEPS: readonly RegExp[] = [
  /^\/api\/warehouse\/receipts\/\d+\/submit$/,
  /^\/api\/warehouse\/inspections\/\d+\/complete$/,
  /^\/api\/warehouse\/putaways\/\d+\/confirm$/,
  /^\/api\/warehouse\/issues\/\d+\/issue$/,
  /^\/api\/warehouse\/issues\/\d+\/issue-split$/,
  /^\/api\/warehouse\/issues\/post-batch$/,
  /^\/api\/warehouse\/outbound-inspections\/\d+\/complete$/,
  /^\/api\/warehouse\/dispatches\/\d+\/acknowledge$/,
  /^\/api\/warehouse\/acknowledgements\/direct-issues\/\d+\/acknowledge$/,
  /^\/api\/indents\/\d+\/acknowledge$/,
];

/** How long to wait before the one re-send — long enough for a flapping link. */
export const RESEND_AFTER_MS = 800;

/** The path of a request URL, absolute or relative, without query or hash. */
export function pathOf(url?: string): string {
  const raw = url ?? "";
  const path = /^https?:\/\//i.test(raw) ? new URL(raw).pathname : raw;
  return path.split(/[?#]/)[0];
}

export function isRunOnceStep(method: string | undefined, url: string | undefined): boolean {
  if ((method ?? "get").toLowerCase() !== "post") return false;
  const path = pathOf(url);
  return RUN_ONCE_STEPS.some((step) => step.test(path));
}

export function newPressKey(): string {
  const uuid = globalThis.crypto?.randomUUID?.();
  return `press-${uuid ?? `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`}`;
}

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/** Did the request get no answer at all — as opposed to an answer that said no? */
function answerLost(error: unknown): boolean {
  if (axios.isCancel(error)) return false;
  return !(error as AxiosError)?.response;
}

/**
 * Wrap an axios adapter so the stock steps get a press key, one safe re-send and
 * in-flight sharing. Every other request goes straight through, untouched.
 */
export function pressOnceAdapter(send: AxiosAdapter, resendAfterMs = RESEND_AFTER_MS): AxiosAdapter {
  const inFlight = new Map<string, Promise<AxiosResponse>>();

  const sendWithOneResend = async (config: InternalAxiosRequestConfig) => {
    try {
      return await send(config);
    } catch (error) {
      if (!answerLost(error)) throw error;
      await wait(resendAfterMs);
      return send(config);
    }
  };

  return (config) => {
    if (!isRunOnceStep(config.method, config.url)) return send(config);
    if (!config.headers.get(PRESS_KEY_HEADER)) config.headers.set(PRESS_KEY_HEADER, newPressKey());
    // Only a body we can compare: a FormData upload is never a stock step anyway.
    const body = typeof config.data === "string" ? config.data : "";
    const twin = `${pathOf(config.url)} ${body}`;
    const running = inFlight.get(twin);
    if (running) return running;
    const attempt = sendWithOneResend(config).finally(() => inFlight.delete(twin));
    inFlight.set(twin, attempt);
    return attempt;
  };
}
