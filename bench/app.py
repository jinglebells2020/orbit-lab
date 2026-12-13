"""Local web console and a single voice controller for the physical bench."""
import asyncio
from contextlib import asynccontextmanager, suppress
import json
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .desk import Conversation, Desk, Reply
from .discovery import NAMES
from .diagnostics import Diagnostics
from .instruments import Bench, Journal
from .intent import parse
from .live import Live, VoiceError, api_client
from .planner import Plan, bench_state
from .routing import CANONICAL, ConversationReply, bench_context, route
from . import labreport, troubleshoot
from .diagram import wiring_svg
from .lab import LabError, analyze, is_why, now as lab_now, offline_plan

WEB = Path(__file__).resolve().parents[1] / "web"
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
DISCOVERY_INTERVAL = 2.0


def create_app(config, path):
    journal = Journal(path)
    desk = Desk(Bench(journal, config))
    diagnostics = Diagnostics(path)
    diagnostics.record("bridge.started", hardware=desk.bench.hardware)
    lock = asyncio.Lock()
    clients = {}
    router_http = None
    command_epoch = 0
    active_voice = None

    async def report_connection(events, revoked):
        if not events and not revoked:
            return
        parts = []
        for kind, verb in (("disconnected", "unplugged"), ("connected", "connected")):
            names = [f"the {NAMES[event['role']]}" if event.get("role") in NAMES else event["model"]
                     for event in events if event["kind"] == kind]
            if names:
                subject = " and ".join(names) if len(names) <= 3 else f"{len(names)} instruments"
                subject = subject[0].upper() + subject[1:]
                parts.append(f"{subject} {'is' if len(names) == 1 else 'are'} {verb}.")
        if any(event["kind"] == "connected" and event.get("role") for event in events):
            parts.append("You can use it now.")
        if revoked:
            parts.append("The pending change was cancelled. Ask again after the instrument reconnects.")
        if not parts:
            return
        text = " ".join(parts)
        connection = active_voice
        if connection and revoked:
            await connection.dismiss_readback(revoked.token)
        async with lock:
            owner = desk.audio_owner
            # Never talk over an operator, an instrument answer or a current approval.
            if (connection and connection is active_voice and owner and desk.voice_status == "listening"
                    and desk.pending is None and connection.can_announce()):
                expression = "concerned" if any(e["kind"] == "disconnected" for e in events) else "warm"
                conversation = desk.conversations.setdefault(owner, Conversation())
                reply = desk.record_reply(conversation, Reply(text, expression=expression))
                connection.announce(reply)
                await broadcast()
            else:
                # Typed sessions see the change in the transcript.
                desk.message("system", text)
                await broadcast()

    lab_tasks = set()

    def http_client():
        nonlocal router_http
        if router_http is None and Live.settings()[1]:
            try:
                router_http = api_client()
            except OSError as exc:
                diagnostics.record("router.unavailable", reason=type(exc).__name__)
        return router_http

    def same_origin(request):
        # Browsers always send Origin on a POST; a page on another site must not drive the bench.
        origin = request.headers.get("origin")
        if not origin:
            return True
        parsed = urlsplit(origin)
        host = request.headers.get("host")
        if config is not None:
            return parsed.netloc == host and parsed.hostname in LOOPBACK
        return parsed.netloc in {host, request.headers.get("x-forwarded-host")}

    def lab_bench_info():
        bench = desk.bench
        info = {"connected": sorted(bench.resources),
                "instruments": {role: bench.profiles.get(role, {}).get("model") for role in bench.resources},
                "wiring_memory": bench.wiring.state()}
        if "supply" in bench.resources:
            info["supply"] = {"max_volts": str(bench.max_volts), "max_current_limit_ma": str(bench.limit * 1000)}
        if "generator" in bench.resources:
            profile = bench.profiles.get("generator", {})
            info["generator"] = {"channels": profile.get("channels", 1), "max_hz": str(profile.get("max_hz", "")),
                                 "has_sync_output": True}
        if "scope" in bench.resources:
            info["scope"] = {"channels": bench.profiles.get("scope", {}).get("channels", 4), "input": "1 megohm",
                             "has_ext_trigger": True}
        return info

    async def announce(text, expression="thoughtful"):
        """Say it if voice is idle and listening; otherwise put it in the transcript."""
        connection = active_voice
        async with lock:
            owner = desk.audio_owner
            if (connection and connection is active_voice and owner and desk.voice_status == "listening"
                    and desk.pending is None and connection.can_announce()):
                conversation = desk.conversations.setdefault(owner, Conversation())
                connection.announce(desk.record_reply(conversation, Reply(text, expression=expression)))
            else:
                desk.message("system", text)
            await broadcast()

    async def run_lab_job(kind, question):
        lab = desk.lab
        if kind == "debug":
            async with lock:
                findings = (lab.debug or {}).get("findings", [])
                transcript = [f"{row['role']}: {row['text']}" for row in list(desk.transcript)[-10:]]
                context = await asyncio.to_thread(troubleshoot.debug_context, desk.bench, lab, question, findings,
                                                  transcript, CANONICAL)
            try:
                result = await troubleshoot.ai_debug(http_client(), context)
            except LabError as exc:
                async with lock:
                    lab.finish_debug(error=str(exc))
                    await broadcast()
                return
            async with lock:
                lab.finish_debug(result)
                diagnostics.record("lab.debug", causes=len(result["causes"]), fixes=result["fixes"])
            fixes = " Say apply the fixes to make the changes." if lab.debug.get("fixes") else ""
            await announce(f"Here's a closer look. {result['summary']}{fixes}")
        elif kind == "report":
            async with lock:
                data = await asyncio.to_thread(labreport.report_data, lab, desk.bench)
            prose, error = None, None
            try:
                prose = await labreport.write_prose(http_client(), data)
            except LabError as exc:
                error = str(exc)
            async with lock:
                if lab.folder is not None:
                    await asyncio.to_thread(labreport.save, lab.folder, data, prose, desk.bench, error)
                else:
                    lab.report_html = labreport.render_html(data, prose, desk.bench, error)
                lab.report = {"status": "ready", "at": lab_now(), "error": error}
                lab.save()
                diagnostics.record("lab.report", ai=prose is not None)
            await announce("Your lab report is ready in the Lab tab." +
                           (" The AI-written parts are missing, but every number is there." if error else ""), "pleased")

    def drain_lab_jobs():
        while desk.lab.jobs:
            kind, question = desk.lab.jobs.pop(0)
            task = asyncio.create_task(run_lab_job(kind, question))
            lab_tasks.add(task)
            task.add_done_callback(lab_tasks.discard)

    async def track_hardware(stopping):
        nonlocal command_epoch
        watch = desk.bench.watch
        last_error = None
        while not stopping.is_set():
            try:
                await asyncio.wait_for(stopping.wait(), timeout=DISCOVERY_INTERVAL)
                return
            except TimeoutError:
                pass
            try:
                # Network language requests and normal instrument commands keep
                # running while the USB bus is enumerated and new IDs are probed.
                scan = await asyncio.to_thread(watch.prepare)
                if stopping.is_set():
                    return
                async with lock:
                    previous = list(watch.events)
                    revoked = None
                    changed = await asyncio.to_thread(watch.apply, scan)
                    if changed:
                        command_epoch += 1
                        revoked = desk.invalidate_devices(changed)
                        diagnostics.record("instruments.changed", affected=sorted(changed))
                        if set(changed) & {"generator", "scope"}:
                            await asyncio.to_thread(desk.bench.orb_home)
                        await broadcast()
                    events = [event for event in watch.events if event not in previous]
                await report_connection(events, revoked)
                last_error = None
            except Exception as exc:
                error = type(exc).__name__
                if error != last_error:
                    diagnostics.record("discovery.error", error=error)
                    last_error = error

    async def orb_startup():
        # The scope is the orb's screen: pick up an orb the generator is still playing, or draw it in home mode.
        await asyncio.sleep(1.5)
        async with lock:
            line = await asyncio.to_thread(desk.bench.orb_home)
            if line:
                diagnostics.record("scope_orb.home", text=line)
                await broadcast()

    @asynccontextmanager
    async def lifespan(app):
        stopping = asyncio.Event()
        monitor = asyncio.create_task(track_hardware(stopping)) if desk.bench.watch is not None else None
        orb = asyncio.create_task(orb_startup())
        try:
            yield
        finally:
            stopping.set()
            orb.cancel()
            with suppress(asyncio.CancelledError):
                await orb
            if monitor:
                await monitor
            if router_http is not None:
                await router_http.aclose()
            await asyncio.to_thread(desk.bench.close)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def revalidate(request, call_next):
        # The page and its scripts change with every update. Make the browser
        # check the ETag on each load so it never mixes old and new files.
        response = await call_next(request)
        response.headers.setdefault("Cache-Control", "no-cache")
        return response

    def status(owner=None):
        model, configured = Live.settings()
        bench = desk.state()
        if bench["pending"] and desk.pending.owner != owner:
            bench["pending"]["token"] = None
        return {
            "type": "state", "model": model, "key_configured": configured,
            "bench": bench,
        }

    async def broadcast():
        if clients:
            await asyncio.gather(
                *(send(json.dumps(status(owner), ensure_ascii=False)) for owner, send in list(clients.items())),
                return_exceptions=True,
            )

    @app.get("/api/state")
    async def state():
        async with lock:
            return status()

    @app.get("/api/journal")
    async def download_journal():
        return Response(await asyncio.to_thread(journal.contents), media_type="application/x-ndjson",
                        headers={"Content-Disposition": 'attachment; filename="bench-commands.jsonl"'})

    @app.get("/api/diagnostics")
    async def download_diagnostics():
        async with lock:
            data = await asyncio.to_thread(diagnostics.archive, desk.bench.hardware, Live.settings()[0], journal.contents)
        return Response(data, media_type="application/zip", headers={
            "Content-Disposition": 'attachment; filename="bench-diagnostics.zip"',
            "Cache-Control": "no-store",
        })

    @app.get("/api/captures/{name}")
    async def download_capture(name: str):
        path = desk.bench.captures.files.get(name)
        if path is None:
            return Response(status_code=404)
        media_type = {".bmp": "image/bmp", ".png": "image/png", ".json": "application/json"}[path.suffix]
        return FileResponse(path, media_type=media_type, filename=path.name)

    @app.get("/api/lab")
    async def lab_state():
        async with lock:
            return desk.lab.full()

    @app.post("/api/lab/analyze")
    async def lab_analyze(request: Request):
        if not same_origin(request):
            return Response(status_code=403)
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": "Send the instructions as JSON."}, status_code=400)
        text = str(body.get("text") or "")
        file = body.get("file") if isinstance(body.get("file"), dict) else None
        if file and len(str(file.get("data", ""))) > 17_000_000:
            return JSONResponse({"error": "That file is too big. Use one under 12 megabytes."}, status_code=413)
        async with lock:
            if desk.lab.analyzing:
                return JSONResponse({"error": "I'm already reading a handout."}, status_code=409)
            desk.lab.analyzing = True
            desk.lab.version += 1
            info = lab_bench_info()
            await broadcast()
        try:
            if body.get("offline"):
                if not text.strip():
                    raise LabError("Paste the instructions as text to use them without the AI.")
                plan = offline_plan(text)
            else:
                plan = await analyze(http_client(), text, info, CANONICAL, file)
        except LabError as exc:
            async with lock:
                desk.lab.analyzing = False
                desk.lab.version += 1
                await broadcast()
            return JSONResponse({"error": str(exc), "offline_possible": bool(text.strip())}, status_code=502)
        async with lock:
            desk.lab.analyzing = False
            desk.lab.load(plan, text or (file or {}).get("name", ""))
            diagnostics.record("lab.loaded", steps=len(plan["steps"]), cables=len(plan["connections"]),
                               offline=bool(body.get("offline")))
            await broadcast()
            return desk.lab.full()

    @app.post("/api/lab/action")
    async def lab_action(request: Request):
        if not same_origin(request):
            return Response(status_code=403)
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": "Send the action as JSON."}, status_code=400)
        action = body.get("action")
        async with lock:
            lab = desk.lab
            try:
                if action == "manual":
                    lab.manual(int(body["step"]) - 1, str(body["name"])[:60], str(body["value"])[:40])
                elif action == "note":
                    old = lab.session["step"] if lab.session else None
                    if lab.session and body.get("step"):
                        lab.session["step"] = int(body["step"]) - 1
                    lab.note(str(body.get("text", ""))[:600])
                    if old is not None:
                        lab.session["step"] = old
                        lab.save()
                elif action == "clear":
                    lab.clear()
                else:
                    return JSONResponse({"error": "Unknown lab action."}, status_code=400)
            except (LabError, KeyError, ValueError, TypeError) as exc:
                return JSONResponse({"error": str(exc) or "That didn't work."}, status_code=400)
            await broadcast()
            return lab.full()

    @app.get("/api/lab/diagram.svg")
    async def lab_diagram(step: int | None = None, theme: str = "dark"):
        async with lock:
            plan = desk.lab.plan
            models = {role: profile.get("model") for role, profile in desk.bench.profiles.items() if role in desk.bench.resources}
        if not plan:
            return Response(status_code=404)
        svg = wiring_svg(plan, step, "light" if theme == "light" else "dark", models)
        return Response(svg, media_type="image/svg+xml")

    @app.get("/api/lab/report")
    async def lab_report(download: bool = False, format: str = "html"):
        lab = desk.lab
        markdown = format == "md"
        path = lab.folder / ("report.md" if markdown else "report.html") if lab.folder else None
        if path is not None and path.exists():
            content = await asyncio.to_thread(path.read_text)
        elif not markdown and getattr(lab, "report_html", None):
            content = lab.report_html
        else:
            return Response("No report yet. Finish the lab first.", status_code=404)
        name = f"{lab.id or 'lab'}-report.{'md' if markdown else 'html'}"
        headers = {"Content-Disposition": f'attachment; filename="{name}"'} if download else {}
        if markdown:
            return Response(content, media_type="text/markdown; charset=utf-8", headers=headers)
        return HTMLResponse(content, headers=headers)

    @app.websocket("/ws")
    async def socket(ws: WebSocket):
        nonlocal command_epoch, active_voice
        origin = ws.headers.get("origin")
        if origin:
            parsed = urlsplit(origin)
            public_host = ws.headers.get("host")
            if config is not None:
                allowed = parsed.netloc == public_host and parsed.hostname in LOOPBACK
            else:
                allowed = parsed.netloc in {public_host, ws.headers.get("x-forwarded-host")}
            if not allowed:
                await ws.close(code=1008)
                return
        await ws.accept()
        owner = uuid4().hex
        send_lock = asyncio.Lock()
        realtime = None
        voice_task = None
        routing_task = None
        progress_task = None
        progress_tag = None
        progress_samples = 0
        progress_fraction = 0.0
        last_progress_at = 0.0

        async def send_raw(payload):
            async with send_lock:
                async with asyncio.timeout(3):
                    await ws.send_text(payload)

        async def send(message):
            await send_raw(json.dumps(message, ensure_ascii=False))

        def mirror_playout(message):
            # Visual telemetry is best effort. A slow monitor must never delay
            # the microphone, speech stream, or the separate playback receipt.
            nonlocal progress_task, progress_tag, progress_samples, progress_fraction, last_progress_at
            if desk.audio_owner != owner or len(clients) < 2 or (progress_task and not progress_task.done()):
                return
            readback = realtime.readback
            if not readback or message.get("tag") != readback.tag:
                return
            samples = message.get("samples")
            level, attack = message.get("level"), message.get("attack")
            if type(samples) is not int or not 0 < samples <= readback.samples:
                return
            if any(type(x) not in (float, int) or not 0 <= x <= 1 for x in (level, attack)):
                return
            now = asyncio.get_running_loop().time()
            if progress_tag != readback.tag:
                progress_tag, progress_samples, progress_fraction = readback.tag, 0, 0.0
            elif samples <= progress_samples or now - last_progress_at < 0.075:
                return
            total = readback.samples if readback.sent else max(readback.estimated_samples, readback.samples)
            fraction = samples / total
            if not readback.sent:
                fraction = min(fraction, 0.95)
            progress_samples, progress_fraction = samples, max(fraction, progress_fraction)
            last_progress_at = now
            payload = json.dumps({"type": "voice.progress", "tag": readback.tag, "turn": readback.expression_turn,
                                  "progress": round(progress_fraction, 4), "level": level, "attack": attack})
            progress_task = asyncio.gather(*(peer(payload) for key, peer in list(clients.items()) if key != owner),
                                           return_exceptions=True)

        async def map_request(text):
            nonlocal router_http
            async with lock:
                epoch = command_epoch
                if desk.dry and parse(text).kind == "help" and desk.banter.match(text, desk.recent(), peek=True):
                    return None                 # a scripted line answers this; no need to ask the router
                context = bench_context(desk.bench)
                scene = desk.scene_brief()
                roles = {"user": "person", "assistant": "bench"}
                history = [f"{roles.get(row['role'], row['role'])}: {row['text']}"
                           for row in list(desk.transcript)[-6:] if row["role"] in roles]
                if router_http is None and Live.settings()[1]:
                    try:
                        router_http = api_client()
                    except OSError as exc:
                        diagnostics.record("router.unavailable", reason=type(exc).__name__)
                # The planner sees the live settings. Reads only, and kept out of the command journal.
                state = None
                if router_http is not None and parse(text).kind == "help":
                    if desk.lab.plan and is_why(text):
                        return None          # the desk answers a lab "why" with a bench check
                    state = await asyncio.to_thread(bench_state, desk.bench)
            mapped = await route(router_http, text, context=context, history=history, state=state,
                                 trace=diagnostics.record, scene=scene)
            if isinstance(mapped, Plan):
                diagnostics.record("router.plan", steps=list(mapped.steps))
            if command_epoch != epoch:
                return ConversationReply("Another bench command came in. Ask again if you still want that change.")
            return mapped

        async def execute(text, token, voice=False, mapped=None):
            # Called under lock. A cancelled turn must finish any in-flight VISA call.
            nonlocal command_epoch
            command_epoch += 1
            operation = asyncio.create_task(asyncio.to_thread(desk.handle, owner, text, token, voice, mapped))
            try:
                reply = await asyncio.shield(operation)
            except asyncio.CancelledError:
                await operation
                await broadcast()
                raise
            diagnostics.record("command.resolved", source="voice" if voice else "console", text=text,
                               mapped=mapped if isinstance(mapped, str) else list(mapped.steps) if isinstance(mapped, Plan) else None,
                               reply=reply.text, confirmation_required=bool(reply.token),
                               spoken_confirmation_ready=bool(voice and token))
            drain_lab_jobs()
            await broadcast()
            return reply

        async def run_command(text, allowed_token, mapped=None):
            async with lock:
                if desk.audio_owner == owner:
                    return await execute(text, allowed_token, True, mapped)

        async def route_typed(text, epoch):
            mapped = await map_request(text)
            async with lock:
                if command_epoch == epoch and owner in clients and desk.audio_owner is None:
                    await execute(text, None, mapped=mapped)
                elif owner in clients:
                    await send({"type": "notice", "text": "A newer bench command superseded that request."})

        async def stop_routing():
            if routing_task:
                routing_task.cancel()
                with suppress(asyncio.CancelledError):
                    await routing_task

        async def capture_token(started_at):
            if desk.pending is None:
                return None
            async with lock:
                return desk.token_for(owner, started_at)

        async def arm(token):
            async with lock:
                accepted = desk.arm(owner, token)
                diagnostics.record("confirmation.speech_ready", accepted=accepted)

        async def transition(value, error=None):
            async with lock:
                if desk.audio_owner != owner:
                    return
                desk.voice_status = value
                if error:
                    diagnostics.record("voice.status_error", state=value, detail=error)
                    desk.discard(owner)
                    desk.message("system", error)
                await broadcast()

        async def voice_loop(connection):
            nonlocal active_voice
            try:
                await connection.open()
                await send({"type": "voice.ready"})
                await transition("listening")
                await connection.run()
            except asyncio.CancelledError:
                raise
            except WebSocketDisconnect:
                pass
            except Exception as exc:
                await transition("error", str(exc) if isinstance(exc, VoiceError) else "Voice disconnected. Check the bridge and try again.")
            finally:
                await connection.close()
                async with lock:
                    if desk.audio_owner == owner:
                        desk.discard(owner)
                        desk.audio_owner = desk.audio_device = None
                        if active_voice is connection:
                            active_voice = None
                        if desk.voice_status != "error":
                            desk.voice_status = "idle"
                        await broadcast()
                with suppress(Exception):
                    await send({"type": "voice.closed"})

        async def stop_voice():
            if voice_task and not voice_task.done():
                async with lock:
                    desk.discard(owner)
                if realtime.ready:
                    with suppress(Exception):
                        await realtime.finish_session()
                        await asyncio.wait_for(asyncio.shield(voice_task), timeout=3)
                if not voice_task.done():
                    voice_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await voice_task

        async with lock:
            clients[owner] = send_raw
            await send(status(owner))

        try:
            while True:
                raw = await ws.receive_text()
                if len(raw) > 12000:
                    await ws.close(code=1009)
                    return
                try:
                    message = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                kind = message.get("type")
                if kind == "voice.start":
                    await stop_routing()
                    async with lock:
                        if desk.audio_owner and desk.audio_owner != owner:
                            await send({"type": "notice", "text": "Another device is using voice."})
                            continue
                        if voice_task and not voice_task.done():
                            continue
                        desk.discard()
                        command_epoch += 1
                        desk.audio_owner = owner
                        desk.audio_device = "M5Stack CoreS3" if message.get("source") == "m5" else "Browser"
                        desk.voice_status = "connecting"
                        diagnostics.record("voice.start_requested", device=desk.audio_device)
                        realtime = Live(send, run_command, capture_token, transition, arm,
                                        trace=diagnostics.record, map_request=map_request)
                        active_voice = realtime
                        voice_task = asyncio.create_task(voice_loop(realtime))
                        await broadcast()
                elif kind == "voice.stop":
                    await stop_voice()
                elif kind == "audio.input" and realtime and voice_task and not voice_task.done() and realtime.ws:
                    with suppress(Exception):
                        await realtime.append(message.get("data"))
                elif kind == "audio.played" and realtime:
                    await realtime.acknowledge(message.get("tag"), message.get("samples"))
                elif kind == "audio.progress" and realtime:
                    mirror_playout(message)
                elif kind == "audio.interrupt" and realtime and desk.audio_owner == owner:
                    async with lock:
                        desk.discard(owner)
                        await broadcast()
                    await realtime.interrupt()
                elif kind == "orb.motion":
                    # The browser orb's phase and voice level, so the scope orb moves with it. No instrument I/O here.
                    if not desk.audio_owner or desk.audio_owner == owner:
                        desk.bench.orb_feel(message)
                elif kind == "confirmation.respond":
                    token, approved = message.get("token"), message.get("approved")
                    if not isinstance(token, str) or not isinstance(approved, bool):
                        continue
                    async with lock:
                        reply = await asyncio.to_thread(desk.respond_on_screen, owner, token, approved)
                        if reply:
                            command_epoch += 1
                        diagnostics.record("confirmation.on_screen", approved=approved, accepted=reply is not None,
                                           reply=reply.text if reply else None)
                        await broadcast()
                    if reply is None:
                        await send({"type": "notice", "text": "That confirmation expired or changed. Check the current readback."})
                    elif realtime and desk.audio_owner == owner:
                        await realtime.dismiss_readback(token)
                elif kind == "lab.command":
                    # Lab buttons work while voice is on: they go through the same desk and the same readback.
                    value = message.get("text")
                    if not isinstance(value, str) or not value.strip() or len(value) > 500:
                        continue
                    await stop_routing()
                    async with lock:
                        await execute(value.strip(), desk.token_for(owner))
                elif kind in {"command", "output.off"}:
                    value = "output off" if kind == "output.off" else message.get("text")
                    if not isinstance(value, str) or not value.strip() or len(value) > 500:
                        continue
                    value = value.strip()
                    await stop_routing()
                    async with lock:
                        if desk.audio_owner and kind != "output.off":
                            await send({"type": "notice", "text": "Use the active microphone or stop voice to type a command."})
                            continue
                        if parse(value).kind == "help":
                            command_epoch += 1
                            if desk.pending_for(owner):
                                desk.discard(owner)
                                await broadcast()
                            routing_task = asyncio.create_task(route_typed(value, command_epoch))
                        else:
                            await execute(value, desk.token_for(owner))
        except (WebSocketDisconnect, TimeoutError):
            pass
        finally:
            await stop_routing()
            if progress_task:
                progress_task.cancel()
                with suppress(asyncio.CancelledError):
                    await progress_task
            async with lock:
                clients.pop(owner, None)
                desk.forget(owner)
                await broadcast()
            await stop_voice()

    app.mount("/", StaticFiles(directory=WEB, html=True), name="web")
    return app
