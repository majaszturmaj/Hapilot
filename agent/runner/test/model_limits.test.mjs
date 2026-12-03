import assert from "node:assert/strict";
import { test } from "node:test";
import { installOverflowMarker, knownModelsFor, markOverflow, OVERFLOW_TYPE } from "../model_limits.mjs";

// llama-server's answer when the prompt is longer than its -c window (the pilot's error of 2026-11-24)
const LLAMA_400 = JSON.stringify({
	error: {
		code: 400,
		message: "request (68828 tokens) exceeds the available context size (65536 tokens), try increasing it",
		type: "exceed_context_size_error",
		n_prompt_tokens: 68828,
		n_ctx: 65536,
	},
});

test("limits become the session's knownModels entry: input budget = window minus the reply reserve", () => {
	assert.deepEqual(knownModelsFor("qwen3.6-27b-q4km", { contextWindow: 65536, maxOutput: 16000 }), {
		"qwen3.6-27b-q4km": { id: "qwen3.6-27b-q4km", contextWindow: 65536, maxInputTokens: 49536, maxTokens: 16000 },
	});
	assert.deepEqual(knownModelsFor("m", { contextWindow: "32768" }), { m: { id: "m", contextWindow: 32768, maxInputTokens: 32768 } });
	assert.equal(knownModelsFor("m", { contextWindow: 8000, maxOutput: 16000 }).m.maxInputTokens, 1024);
});

test("no limits, no entry (the runner behaves as before)", () => {
	assert.equal(knownModelsFor("m", undefined), undefined);
	assert.equal(knownModelsFor("m", { contextWindow: 0 }), undefined);
	assert.equal(knownModelsFor("m", { contextWindow: "abc" }), undefined);
	assert.equal(knownModelsFor("", { contextWindow: 65536 }), undefined);
});

test("llama.cpp's overflow gets the type and words the SDK classifies as a context overflow", () => {
	const body = JSON.parse(markOverflow(400, LLAMA_400));
	assert.equal(body.error.type, OVERFLOW_TYPE);
	assert.equal(body.error.code, 400);
	assert.equal(body.error.n_ctx, 65536);
	assert.match(body.error.message, /^request \(68828 tokens\) exceeds the available context size .* \(context length exceeded\)$/);
	// the SDK's own patterns (@cline/llms 0.2.0) then match the message too
	assert.match(body.error.message, /\bcontext\s*(?:length|window|limit)\b/i);
	assert.equal(JSON.parse(markOverflow(400, JSON.stringify(body))).error.message, body.error.message);
});

test("a plain-text overflow answer becomes a JSON error", () => {
	const body = JSON.parse(markOverflow(413, "the request exceeds the available context size"));
	assert.deepEqual(Object.keys(body.error).sort(), ["code", "message", "type"]);
	assert.equal(body.error.code, 413);
});

test("other errors pass unchanged", () => {
	assert.equal(markOverflow(400, JSON.stringify({ error: { message: "bad tool schema" } })), null);
	assert.equal(markOverflow(500, LLAMA_400), null);
	assert.equal(markOverflow(400, undefined), null);
});

test("the fetch wrapper rewrites only llama.cpp's overflow answer", async () => {
	const saved = globalThis.fetch;
	const answers = [
		new Response(LLAMA_400, { status: 400, headers: { "content-type": "application/json; charset=utf-8", "content-length": "1" } }),
		new Response('{"error":{"message":"bad"}}', { status: 400 }),
		new Response('{"ok":true}', { status: 200 }),
	];
	let marked = 0;
	try {
		globalThis.fetch = async () => answers.shift();
		installOverflowMarker(() => {
			marked += 1;
		});
		installOverflowMarker(); // a second install does not wrap twice
		const first = await globalThis.fetch("http://model:8000/v1/chat/completions", { method: "POST", body: "{}" });
		assert.equal(first.status, 400);
		assert.equal((await first.json()).error.type, OVERFLOW_TYPE);
		assert.equal(first.headers.get("content-length"), null);
		const second = await globalThis.fetch("http://model:8000/v1/chat/completions");
		assert.equal((await second.json()).error.message, "bad");
		const third = await globalThis.fetch("http://model:8000/v1/models");
		assert.deepEqual(await third.json(), { ok: true });
		assert.equal(marked, 1);
	} finally {
		globalThis.fetch = saved;
	}
});
