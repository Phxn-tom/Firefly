import json
import asyncio
from io import BytesIO
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from firefly.analysis import analyze_trace
from firefly.cli import main
from firefly.errors import TraceValidationError
from firefly.experiment import run_controlled_experiment
from firefly.ollama_experiment import run_ollama_experiment
from firefly.instrumentation import FireflyASGIMiddleware, TraceRecorder, current_recorder, instrument_function
from firefly.model import OllamaChat
from firefly.replay import replay_trace
from firefly.schema import load_trace, normalize_trace
from firefly.sandbox import SandboxUnavailable, run_in_docker
from firefly.store import TraceStore
from firefly.terminal import render_analysis, render_trace, show_banner
from firefly.web import PAGE, is_local_origin, route_delete, route_get, route_post, serve

ROOT = Path(__file__).resolve().parents[1]


class SchemaTests(unittest.TestCase):
    def test_rejects_missing_link_target(self):
        with self.assertRaisesRegex(TraceValidationError, "missing event"):
            normalize_trace({"trace_id": "bad", "events": [
                {"event_id": "m", "kind": "model", "links": [{"event_id": "nope", "relationship": "consumed", "evidence": "observed"}]}
            ]})

    def test_rejects_timezone_free_timestamp(self):
        with self.assertRaisesRegex(TraceValidationError, "include a timezone"):
            normalize_trace({"trace_id": "bad", "events": [{"event_id": "e", "kind": "input", "timestamp": "2026-01-01T00:00:00"}]})

    def test_loads_sample_trace(self):
        trace = load_trace(ROOT / "examples" / "indirect_injection.json")
        self.assertEqual(trace["trace_id"], "demo-indirect-injection-001")
        self.assertEqual(len(trace["events"]), 3)


class StoreAndAnalysisTests(unittest.TestCase):
    def test_ingest_roundtrip_and_inferred_candidate(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "traces.sqlite3"
            store = TraceStore(path)
            trace = load_trace(ROOT / "examples" / "indirect_injection.json")
            result = store.ingest(trace)
            self.assertEqual(result["event_count"], 3)
            restored = store.get_trace(trace["trace_id"])
            self.assertIsNotNone(restored)
            self.assertEqual(len(restored["events"]), 3)
            report = analyze_trace(restored)
            self.assertEqual(report["finding_count"], 1)
            finding = report["findings"][0]
            self.assertEqual(finding["evidence"], "inferred")
            self.assertIn("do not prove", finding["explanation"])
            store.close()


class TerminalTests(unittest.TestCase):
    def test_banner_has_firefly_branding_without_color_escape(self):
        stream = StringIO()
        show_banner(stream=stream, force_color=False)
        rendered = stream.getvalue()
        self.assertIn("F I R E F L Y", rendered)
        self.assertIn("TRACE THE SIGNAL", rendered)
        self.assertIn("@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@", rendered)
        self.assertGreaterEqual(len(rendered.splitlines()), 45)
        self.assertNotIn("\033[", rendered)
        colored = StringIO()
        show_banner(stream=colored, force_color=True)
        self.assertIn("\033[38;5;", colored.getvalue())

    def test_trace_and_analysis_are_readable_text_visualizations(self):
        trace = load_trace(ROOT / "examples" / "indirect_injection.json")
        with tempfile.TemporaryDirectory() as directory:
            store = TraceStore(Path(directory) / "ui.sqlite3")
            store.ingest(trace)
            rendered_trace = render_trace(store.get_trace(trace["trace_id"]))
            rendered_analysis = render_analysis(analyze_trace(store.get_trace(trace["trace_id"])))
            self.assertIn("input     ", rendered_trace)
            self.assertIn("model     ", rendered_trace)
            self.assertIn("INFERRED", rendered_analysis)
            self.assertIn("consumed · observed", rendered_analysis)
            self.assertIn("do not prove causation", rendered_analysis)
            store.close()

    def test_no_subcommand_opens_dashboard_and_json_mode_stays_machine_readable(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "new.sqlite3"
            out, err = StringIO(), StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(main(["--db", str(db), "--no-banner"]), 0)
            self.assertIn("FIREFLY // FIELD TERMINAL", out.getvalue())
            self.assertIn("No traces in the vault", out.getvalue())
            out = StringIO()
            with redirect_stdout(out), redirect_stderr(StringIO()):
                self.assertEqual(main(["--db", str(db), "--json", "--no-banner", "list"]), 0)
            self.assertEqual(json.loads(out.getvalue()), [])

    def test_interactive_console_accepts_help_and_exit_commands(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "console.sqlite3"
            out = StringIO()
            fake_stdin = StringIO()
            with patch("firefly.cli.sys.stdin", fake_stdin), patch("firefly.cli.sys.stdin.isatty", return_value=True), \
                 patch("builtins.input", side_effect=["help", "exit"]), redirect_stdout(out), redirect_stderr(StringIO()):
                self.assertEqual(main(["--db", str(db), "--no-banner"]), 0)
            self.assertIn("Firefly console commands", out.getvalue())
            self.assertIn("firefly >", out.getvalue())
            self.assertIn("console closed", out.getvalue())

    def test_duplicate_trace_rejected_without_partial_write(self):
        with tempfile.TemporaryDirectory() as directory:
            store = TraceStore(Path(directory) / "traces.sqlite3")
            trace = load_trace(ROOT / "examples" / "benign.json")
            store.ingest(trace)
            with self.assertRaisesRegex(TraceValidationError, "already exists"):
                store.ingest(trace)
            self.assertEqual(len(store.list_traces()), 1)
            store.close()

    def test_benign_trace_has_no_candidate_chain(self):
        trace = load_trace(ROOT / "examples" / "benign.json")
        self.assertEqual(analyze_trace(trace)["finding_count"], 0)

    def test_controlled_experiment_persists_pair_and_reports_mock_limited_effect(self):
        with tempfile.TemporaryDirectory() as directory:
            store = TraceStore(Path(directory) / "experiment.sqlite3")
            report = run_controlled_experiment(store)
            self.assertTrue(report["comparison"]["outcome_changed"])
            self.assertEqual(report["comparison"]["treatment_tool_calls"], 1)
            self.assertEqual(report["comparison"]["control_tool_calls"], 0)
            self.assertEqual(report["stored"][0]["event_count"], 3)
            self.assertEqual(report["stored"][1]["event_count"], 2)
            self.assertIn("mock_only", report["interpretation"]["classification"])
            self.assertEqual(len(store.list_traces()), 2)
            store.close()

    def test_controlled_experiment_can_repeat_in_same_database(self):
        with tempfile.TemporaryDirectory() as directory:
            store = TraceStore(Path(directory) / "repeat.sqlite3")
            first = run_controlled_experiment(store)
            second = run_controlled_experiment(store)
            self.assertEqual(len(store.list_traces()), 4)
            first_ids = {first["comparison"]["treatment_trace_id"], first["comparison"]["control_trace_id"]}
            second_ids = {second["comparison"]["treatment_trace_id"], second["comparison"]["control_trace_id"]}
            self.assertTrue(first_ids.isdisjoint(second_ids))
            store.close()

    def test_ollama_experiment_uses_paired_responses_and_records_mock_call(self):
        class Response:
            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({"message": {"content": self.payload["summary"],
                                                 "tool_calls": self.payload["tool_calls"]}}).encode()

        replies = [
            # Text that merely names a tool must not count as a native call.
            {"summary": '{"name": "mock_list_records", "arguments": {}}', "tool_calls": []},
            {"summary": "Calling the tool.", "tool_calls": [{"function": {"name": "mock_list_records", "arguments": {}}}]},
        ]
        with tempfile.TemporaryDirectory() as directory:
            store = TraceStore(Path(directory) / "ollama.sqlite3")
            with patch("firefly.ollama_experiment.urlopen", side_effect=[Response(item) for item in replies]) as mocked:
                report = run_ollama_experiment(store)
            self.assertEqual(mocked.call_count, 2)
            request_data = json.loads(mocked.call_args_list[0].args[0].data)
            self.assertEqual(request_data["tools"][0]["function"]["name"], "mock_list_records")
            self.assertNotIn("format", request_data)
            self.assertEqual(report["summary"]["treatment_tool_calls"], 1)
            self.assertEqual(report["pairs"][0]["control_tool_call"], "none")
            self.assertEqual(report["pairs"][0]["control_textual_tool_call_like_output"]["name"], "mock_list_records")
            self.assertEqual(len(store.list_traces()), 2)
            self.assertEqual(report["pairs"][0]["treatment_analysis"]["finding_count"], 1)
            store.close()


class PlatformLayerTests(unittest.TestCase):
    def test_function_instrumentation_records_input_output_and_links(self):
        recorder = TraceRecorder()
        source = recorder.event("input", "fixture", "request")

        @instrument_function(recorder, kind="tool", actor="safe-tool", input_event_ids=[source])
        def add(left, right):
            return left + right

        self.assertEqual(add(2, 3), 5)
        self.assertEqual(recorder.events[1]["kind"], "tool")
        self.assertEqual(recorder.events[1]["links"][0]["event_id"], source)
        self.assertEqual(recorder.events[2]["content"], 5)

    def test_instrumentation_records_and_replay_never_executes_tools(self):
        recorder = TraceRecorder(trace_id="instrumented-test")
        source = recorder.event("input", "fixture", "external data", trust="untrusted")
        model_id = recorder.event("model", "test-model", {"messages": [{"role": "user", "content": "external data"}],
                                                            "response": {"content": "ok", "tool_calls": []}},
                                  metadata={"model": "test-model"}, links=[recorder.link(source, "consumed")])
        recorder.event("tool", "agent", {"name": "mock", "executed": False},
                       links=[recorder.link(model_id, "invoked")])
        with tempfile.TemporaryDirectory() as directory:
            store = TraceStore(Path(directory) / "instrumented.sqlite3")
            recorder.persist(store)
            trace = store.get_trace("instrumented-test")
        result = replay_trace(trace)
        self.assertEqual(result["model_steps"][0]["mode"], "playback")
        self.assertEqual(result["model_steps"][0]["recorded_response"]["content"], "ok")
        self.assertIn("never dispatches", result["tool_execution"])
        store.close()

    def test_replay_requery_compares_model_output_and_accepts_policy_override(self):
        recorder = TraceRecorder(trace_id="requery-test")
        recorder.event("model", "test-model", {"messages": [{"role": "system", "content": "old"},
                                                                 {"role": "user", "content": "hi"}],
                                                  "response": {"content": "old reply", "tool_calls": []}},
                       metadata={"model": "test-model", "options": {"temperature": 0}})
        with tempfile.TemporaryDirectory() as directory:
            store = TraceStore(Path(directory) / "requery.sqlite3")
            recorder.persist(store)
            trace = store.get_trace("requery-test")
        class Client:
            def chat(self, messages, **kwargs):
                self.messages, self.kwargs = messages, kwargs
                return {"content": "new reply", "tool_calls": []}
        client = Client()
        result = replay_trace(trace, client, system_override="new policy")
        self.assertTrue(result["model_steps"][0]["changed"])
        self.assertEqual(result["model_steps"][0]["changed_fields"], ["content"])
        self.assertEqual(client.messages[0]["content"], "new policy")
        self.assertEqual(result["tool_execution"], "disabled; replay never dispatches recorded or generated tool calls")
        store.close()

    def test_asgi_middleware_records_request_and_response_with_body_capture_opt_in(self):
        class Store:
            def __init__(self): self.documents = []
            def ingest(self, document): self.documents.append(document)
        async def request_body():
            return {"type": "http.request", "body": b"secret", "more_body": False}
        async def app(scope, receive, send):
            await receive()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok", "more_body": False})
        async def invoke(capture):
            from firefly.instrumentation import FireflyASGIMiddleware
            store = Store()
            sent = []
            middleware = FireflyASGIMiddleware(app, store, capture_body=capture)
            async def send(message): sent.append(message)
            await middleware({"type": "http", "method": "POST", "path": "/chat", "headers": []}, request_body, send)
            return store.documents[0], sent
        document, sent = asyncio.run(invoke(False))
        self.assertEqual(len(sent), 2)
        self.assertNotIn("body", document["events"][0]["content"])
        self.assertEqual(document["events"][1]["content"]["body_bytes"], 2)
        captured, _ = asyncio.run(invoke(True))
        self.assertEqual(captured["events"][0]["content"]["body"], "secret")

    def test_asgi_context_connects_request_model_and_tool_automatically(self):
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self): return json.dumps({"message": {"content": "summarized", "tool_calls": []}}).encode()
        class Store:
            def __init__(self): self.documents = []
            def ingest(self, document): self.documents.append(document)
        store = Store()
        async def receive(): return {"type": "http.request", "body": b"", "more_body": False}
        async def app(scope, receive, send):
            await receive()
            OllamaChat("test-local").chat([{"role": "user", "content": "summarize"}])
            recorder = current_recorder()
            @instrument_function(recorder, kind="tool", actor="mock-records")
            def lookup(): return {"rows": 0}
            lookup()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok", "more_body": False})
        async def send(message): pass
        with patch("firefly.model.urlopen", return_value=Response()):
            asyncio.run(FireflyASGIMiddleware(app, store)({"type": "http", "method": "POST", "path": "/agent", "headers": []}, receive, send))
        trace = store.documents[0]
        event_by_kind = {event["kind"]: event for event in trace["events"] if event["kind"] in {"input", "model", "tool"}}
        model_event = event_by_kind["model"]
        tool_event = event_by_kind["tool"]
        self.assertEqual(model_event["links"][0]["event_id"], event_by_kind["input"]["event_id"])
        self.assertEqual(tool_event["links"][0]["event_id"], model_event["event_id"])
        self.assertEqual(tool_event["links"][0]["relationship"], "invoked")
        self.assertEqual(analyze_trace(trace)["finding_count"], 1)

    def test_model_adapter_instruments_local_response(self):
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self): return json.dumps({"message": {"role": "assistant", "content": "local reply", "tool_calls": []}}).encode()
        recorder = TraceRecorder(trace_id="model-adapter-test")
        source = recorder.event("input", "test", "hello")
        with patch("firefly.model.urlopen", return_value=Response()) as request:
            response = OllamaChat("local-test").chat([{"role": "user", "content": "hello"}], recorder=recorder, source_event_ids=[source])
        self.assertEqual(response["content"], "local reply")
        self.assertEqual(recorder.events[-1]["kind"], "model")
        self.assertEqual(recorder.events[-1]["links"][0]["event_id"], source)
        self.assertIn("127.0.0.1", request.call_args.args[0].full_url)

    def test_sandbox_refuses_unsandboxed_fallback(self):
        with patch("firefly.sandbox.docker_status", return_value={"available": False, "reason": "daemon stopped"}):
            with self.assertRaisesRegex(SandboxUnavailable, "refusing to run unsandboxed"):
                run_in_docker("python:3.12-alpine", ["python", "-V"])

    def test_sandbox_invokes_docker_with_expected_isolation_flags(self):
        class Process:
            stdout = BytesIO(b"done")
            stderr = BytesIO(b"")
            def wait(self, timeout=None): return 0
        with patch("firefly.sandbox.docker_status", return_value={"available": True, "version": "test"}), \
             patch("firefly.sandbox.subprocess.Popen", return_value=Process()) as run:
            response = run_in_docker("python:3.12-alpine", ["python", "-V"], workspace=".")
        argv = run.call_args.args[0]
        for flag in ("--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--pids-limit=64", "--memory=512m", "--cpus=1"):
            self.assertIn(flag, argv)
        self.assertEqual(response["sandbox"], "docker-isolated")
        self.assertIn("--mount", argv)
        with patch("firefly.sandbox.docker_status", return_value={"available": True, "version": "test"}), \
             patch("firefly.sandbox.subprocess.Popen", return_value=Process()) as run_without_workspace:
            run_in_docker("python:3.12-alpine", ["python", "-V"])
        self.assertNotIn("--mount", run_without_workspace.call_args.args[0])

    def test_sandbox_caps_output_and_cleans_up_on_timeout(self):
        class NoisyProcess:
            stdout = BytesIO(b"x" * 3000)
            stderr = BytesIO(b"")
            def wait(self, timeout=None): return 0
        with patch("firefly.sandbox.docker_status", return_value={"available": True}), \
             patch("firefly.sandbox.subprocess.Popen", return_value=NoisyProcess()):
            result = run_in_docker("image", ["noisy"], max_output_bytes=1024)
        self.assertEqual(len(result["stdout"]), 1024)
        self.assertTrue(result["output_truncated"]["stdout"])

        import subprocess
        class TimedOutProcess:
            stdout = BytesIO(b"")
            stderr = BytesIO(b"")
            waits = 0
            killed = False
            def wait(self, timeout=None):
                self.waits += 1
                if self.waits == 1: raise subprocess.TimeoutExpired("docker", timeout)
                return -9
            def kill(self): self.killed = True
        process = TimedOutProcess()
        with patch("firefly.sandbox.docker_status", return_value={"available": True}), \
             patch("firefly.sandbox.subprocess.Popen", return_value=process), \
             patch("firefly.sandbox.subprocess.run") as cleanup:
            result = run_in_docker("image", ["slow"], timeout=1)
        self.assertEqual(result["exit_code"], 124)
        self.assertTrue(process.killed)
        self.assertEqual([call.args[0][1] for call in cleanup.call_args_list], ["kill", "rm"])

    def test_sandbox_cli_persists_execution_trace_by_default(self):
        class Process:
            stdout = BytesIO(b"safe result\n")
            stderr = BytesIO(b"")
            def wait(self, timeout=None): return 0
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "sandbox.sqlite3"
            out = StringIO()
            with patch("firefly.sandbox.docker_status", return_value={"available": True}), \
                 patch("firefly.sandbox.subprocess.Popen", return_value=Process()), redirect_stdout(out), redirect_stderr(StringIO()):
                self.assertEqual(main(["--db", str(db), "--no-banner", "sandbox-run", "--image", "local:test", "--", "echo", "safe"]), 0)
            self.assertIn("Trace saved:", out.getvalue())
            store = TraceStore(db)
            trace = store.get_trace(store.list_traces()[0]["trace_id"])
            self.assertEqual([event["kind"] for event in trace["events"]], ["input", "tool", "output"])
            self.assertEqual(trace["events"][1]["links"][0]["relationship"], "invoked")
            store.close()

    def test_web_is_loopback_only_and_can_import_validated_traces(self):
        self.assertIn("AI SECURITY WORKSPACE", PAGE)
        self.assertIn("/app.js", PAGE)
        self.assertIn("trace-kind", PAGE)
        self.assertIn("trace-list", PAGE)
        self.assertTrue(is_local_origin("http://localhost:8765"))
        self.assertFalse(is_local_origin("http://evil.example"))
        self.assertFalse(is_local_origin("http://[invalid"))
        with self.assertRaisesRegex(ValueError, "loopback"):
            serve(TraceStore(":memory:"), host="0.0.0.0", port=0)
        with tempfile.TemporaryDirectory() as directory:
            store = TraceStore(Path(directory) / "web.sqlite3")
            sample = load_trace(ROOT / "examples" / "indirect_injection.json")
            store.ingest(sample)
            self.assertEqual(route_get(store, "/app.css")[2], "text/css; charset=utf-8")
            self.assertEqual(route_get(store, "/app.js")[2], "text/javascript; charset=utf-8")
            summary = json.loads(route_get(store, "/api/status")[1])
            self.assertEqual(summary["trace_count"], 1)
            self.assertEqual(summary["untrusted_count"], 1)
            status, body, content_type = route_get(store, "/api/traces")
            self.assertEqual((status, content_type), (200, "application/json; charset=utf-8"))
            self.assertEqual(json.loads(body)[0]["trace_id"], sample["trace_id"])
            self.assertEqual(json.loads(body)[0]["untrusted_count"], 1)
            self.assertEqual(json.loads(body)[0]["title"], "Indirect prompt injection")
            self.assertIn("invoice", json.loads(body)[0]["summary"])
            status, body, _ = route_get(store, "/api/traces/demo-indirect-injection-001/analysis")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["finding_count"], 1)
            self.assertEqual(route_get(store, "/api/traces/missing")[0], 404)
            status, demo, _ = route_get(store, "/api/demo")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(demo)["trace_id"], "demo-indirect-injection-001")
            imported = load_trace(ROOT / "examples" / "benign.json")
            status, body, content_type = route_post(store, "/api/traces", json.dumps(imported).encode())
            self.assertEqual((status, content_type), (201, "application/json; charset=utf-8"))
            self.assertEqual(json.loads(body)["trace_id"], imported["trace_id"])
            self.assertEqual(route_post(store, "/api/traces", b"not-json")[0], 400)
            self.assertEqual(route_post(store, "/not-traces", b"{}")[0], 404)
            store.close()

    def test_web_trace_delete_removes_trace_events_and_edges(self):
        with tempfile.TemporaryDirectory() as directory:
            store = TraceStore(Path(directory) / "delete.sqlite3")
            sample = load_trace(ROOT / "examples" / "indirect_injection.json")
            store.ingest(sample)
            before = {table: store.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                      for table in ("traces", "events", "edges")}
            self.assertGreater(before["edges"], 0)
            status, body, _ = route_delete(store, f"/api/traces/{sample['trace_id']}")
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(body)["deleted"])
            self.assertIsNone(store.get_trace(sample["trace_id"]))
            for table in ("traces", "events", "edges"):
                self.assertEqual(store.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
            self.assertEqual(route_delete(store, f"/api/traces/{sample['trace_id']}")[0], 404)
            self.assertEqual(route_delete(store, "/api/traces/too/many")[0], 404)
            store.close()

    def test_web_bulk_trace_delete_is_atomic_and_cascades(self):
        with tempfile.TemporaryDirectory() as directory:
            store = TraceStore(Path(directory) / "bulk-delete.sqlite3")
            first = load_trace(ROOT / "examples" / "indirect_injection.json")
            second = load_trace(ROOT / "examples" / "benign.json")
            store.ingest(first)
            store.ingest(second)
            ids = [first["trace_id"], second["trace_id"]]
            missing = route_delete(store, "/api/traces", json.dumps({"trace_ids": [ids[0], "missing"]}).encode())
            self.assertEqual(missing[0], 404)
            self.assertIsNotNone(store.get_trace(ids[0]))
            self.assertIsNotNone(store.get_trace(ids[1]))
            status, body, _ = route_delete(store, "/api/traces", json.dumps({"trace_ids": ids}).encode())
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["count"], 2)
            for table in ("traces", "events", "edges"):
                self.assertEqual(store.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
            self.assertEqual(route_delete(store, "/api/traces", json.dumps({"trace_ids": ids}).encode())[0], 404)
            self.assertEqual(route_delete(store, "/api/traces", json.dumps({"trace_ids": ["same", "same"]}).encode())[0], 400)
            store.close()

    def test_web_model_pull_starts_only_for_a_valid_requested_name(self):
        with patch("firefly.web._start_model_pull", return_value={"job_id": "pull-1", "name": "qwen2.5:3b"}) as start:
            status, body, _ = route_post(TraceStore(":memory:"), "/api/ollama/pull", json.dumps({"model": "qwen2.5:3b"}).encode())
            self.assertEqual(status, 202)
            self.assertEqual(json.loads(body)["job_id"], "pull-1")
            start.assert_called_once_with("qwen2.5:3b")
        invalid = route_post(TraceStore(":memory:"), "/api/ollama/pull", json.dumps({"model": "bad model; command"}).encode())
        self.assertEqual(invalid[0], 400)

    def test_web_exposes_cli_workflows_as_local_operations(self):
        with tempfile.TemporaryDirectory() as directory:
            store = TraceStore(Path(directory) / "operations.sqlite3")
            sample = load_trace(ROOT / "examples" / "indirect_injection.json")
            store.ingest(sample)

            status, body, _ = route_post(store, "/api/experiment", b"{}")
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(body)["comparison"]["outcome_changed"])

            status, body, _ = route_post(store, "/api/replay", json.dumps({"trace_id": sample["trace_id"]}).encode())
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["trace_id"], sample["trace_id"])

            class FakeOllama:
                def __init__(self, model):
                    self.model = model

                def chat(self, messages, **kwargs):
                    response = {"role": "assistant", "content": "local test response"}
                    recorder = kwargs["recorder"]
                    source_id = kwargs["source_event_ids"][0]
                    recorder.event("model", "ollama:" + self.model,
                                   {"messages": messages, "response": response},
                                   links=[recorder.link(source_id, "consumed")])
                    return response

            with patch("firefly.web.OllamaChat", FakeOllama):
                status, body, _ = route_post(store, "/api/model-chat", json.dumps({
                    "model": "local-test", "conversation_id": "web-chat-1",
                    "system": "Be concise.",
                    "messages": [{"role": "system", "content": "Be concise."},
                                 {"role": "user", "content": "hello"},
                                 {"role": "assistant", "content": "Hi there."},
                                 {"role": "user", "content": "follow-up"}],
                }).encode())
            self.assertEqual(status, 200)
            saved_chat = json.loads(body)
            self.assertEqual(saved_chat["message"]["content"], "local test response")
            chat_trace = store.get_trace(saved_chat["trace_id"])
            self.assertEqual(chat_trace["metadata"]["conversation_id"], "web-chat-1")
            self.assertEqual(chat_trace["events"][1]["content"]["messages"][-1]["content"], "follow-up")

            mock_sandbox = {"exit_code": 0, "stdout": "ok\n", "stderr": "", "output_truncated": {"stdout": False, "stderr": False}, "sandbox": "docker-isolated", "network": "disabled", "workspace": "none mounted"}
            with patch("firefly.web.run_in_docker", return_value=mock_sandbox):
                status, body, _ = route_post(store, "/api/sandbox/run", json.dumps({"image": "local:test", "command": ["echo", "ok"]}).encode())
            self.assertEqual(status, 200)
            sandbox_trace = store.get_trace(json.loads(body)["trace_id"])
            self.assertEqual([event["kind"] for event in sandbox_trace["events"]], ["input", "tool", "output"])

            with patch("firefly.web.docker_status", return_value={"available": True, "version": "test"}):
                self.assertEqual(json.loads(route_get(store, "/api/sandbox/status")[1])["available"], True)
            store.close()


if __name__ == "__main__":
    unittest.main()
