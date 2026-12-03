/**
 * Hapilot v3: the local model's context limits for the Cline SDK, and llama.cpp's "too long" error in a form the SDK
 * recognises (found on the pilot, 2026-11-24: a chat failed with "request (68828 tokens) exceeds the available context
 * size (65536 tokens)", and every later message in that chat failed the same way).
 *
 * 1. Limits. In SDK 0.2.0 automatic compaction runs only when the session's model info has a context window
 *    (@cline/core: the compaction hook returns early in "auto" mode without `maxInputTokens`/`contextWindow`). A model
 *    served by llama-server under a custom name has no catalogue entry, so compaction never ran. `knownModelsFor` gives
 *    the session `knownModels[modelId] = {contextWindow, maxInputTokens, maxTokens}`: compaction then starts at 90% of
 *    the input budget (the window minus the reply reserve), and requests carry max_tokens ≤ the reply reserve.
 * 2. Overflow. When the provider rejects a request as too long, the SDK compacts once and retries — but only for an
 *    error it classifies as a context overflow (code `context_length_exceeded` or words like "context length").
 *    llama.cpp answers HTTP 400 with type `exceed_context_size_error` and "exceeds the available context size", which
 *    the SDK files as "unknown". The runner wraps fetch: such a response gets type `context_length_exceeded` and the
 *    words "(context length exceeded)" added to its message; everything else passes unchanged.
 *
 * Plain functions, unit-tested (test/model_limits.test.mjs).
 */

const MIN_INPUT_TOKENS = 1024;
const OVERFLOW_TEXT = /exceeds the available context size|exceed_context_size_error/i;
const OVERFLOW_STATUSES = new Set([400, 413]);
export const OVERFLOW_TYPE = "context_length_exceeded";
const OVERFLOW_NOTE = " (context length exceeded)";

function positive(value) {
	const n = Number(value);
	return Number.isFinite(n) && n > 0 ? Math.floor(n) : undefined;
}

/** {contextWindow, maxOutput} of the spec → the session's knownModels entry; undefined without a context window. */
export function knownModelsFor(modelId, limits) {
	const contextWindow = positive(limits?.contextWindow);
	if (!modelId || contextWindow === undefined) return undefined;
	const maxOutput = positive(limits?.maxOutput);
	const maxInputTokens = Math.max(MIN_INPUT_TOKENS, contextWindow - (maxOutput ?? 0));
	const info = { id: String(modelId), contextWindow, maxInputTokens };
	if (maxOutput !== undefined) info.maxTokens = maxOutput;
	return { [String(modelId)]: info };
}

/** The body of an error response rewritten as a context overflow the SDK recognises, or null (not llama.cpp's). */
export function markOverflow(status, text) {
	if (!OVERFLOW_STATUSES.has(status) || typeof text !== "string" || !OVERFLOW_TEXT.test(text)) return null;
	let data;
	try {
		data = JSON.parse(text);
	} catch {
		data = null;
	}
	if (!data || typeof data !== "object" || Array.isArray(data)) {
		return JSON.stringify({ error: { code: status, message: `${text.trim()}${OVERFLOW_NOTE}`, type: OVERFLOW_TYPE } });
	}
	const error = data.error && typeof data.error === "object" ? { ...data.error } : { message: String(data.error ?? text) };
	const message = String(error.message ?? "");
	error.message = message.includes(OVERFLOW_NOTE.trim()) ? message : `${message}${OVERFLOW_NOTE}`;
	error.type = OVERFLOW_TYPE;
	return JSON.stringify({ ...data, error });
}

/** Wrap globalThis.fetch so llama.cpp's "too long" answer reaches the SDK as an overflow; onMarked() for the trace. */
export function installOverflowMarker(onMarked = () => {}) {
	const original = globalThis.fetch;
	if (typeof original !== "function" || original.hapilotOverflowMarker) return;
	const wrapped = async (input, init) => {
		const response = await original(input, init);
		if (response.ok || !OVERFLOW_STATUSES.has(response.status)) return response;
		let text;
		try {
			text = await response.clone().text();
		} catch {
			return response;
		}
		const body = markOverflow(response.status, text);
		if (body === null) return response;
		onMarked();
		const headers = new Headers(response.headers);
		headers.set("content-type", "application/json");
		headers.delete("content-length");
		return new Response(body, { status: response.status, statusText: response.statusText, headers });
	};
	wrapped.hapilotOverflowMarker = true;
	globalThis.fetch = wrapped;
}
