from __future__ import annotations

import asyncio
from typing import Awaitable, Callable

from .audio_engine import parse_pcm_rate
from .config import CrossSettings
from .tools_schema import CROSS_SYSTEM_INSTRUCTION, FUNCTION_DECLARATIONS
from .tpm_budget import TpmBudgeter


class GeminiLiveBridge:
    """
    Async bidirectional WebSocket bridge using google-genai >= 3.x (v1beta).
    Targets `gemini-4-live` (free AI Studio key: $0, 65k input TPM, 3 concurrent sessions).
    """

    def __init__(
        self,
        api_key: str,
        settings: CrossSettings,
        budget: TpmBudgeter,
        on_audio_chunk: Callable[[bytes, int], None],
        on_turn_complete: Callable[[], None],
        on_text_out: Callable[[str], None],
        on_transcript_in: Callable[[str], None],
        on_tool_call: Callable[[str, str, dict], Awaitable[dict]],
        on_status: Callable[[str], None],
        on_interrupt: Callable[[], None],
    ) -> None:
        self.api_key = api_key
        self.settings = settings
        self.budget = budget
        self._on_audio_chunk = on_audio_chunk
        self._on_turn_complete = on_turn_complete
        self._on_text_out = on_text_out
        self._on_transcript_in = on_transcript_in
        self._on_tool_call = on_tool_call
        self._on_status = on_status
        self._on_interrupt = on_interrupt

        self._session = None
        self._connected = False
        self._stop_event = asyncio.Event()
        self._send_queue: asyncio.Queue[tuple[str, object]] = asyncio.Queue(maxsize=160)

    @property
    def is_connected(self) -> bool:
        return self._connected

    def request_stop(self) -> None:
        self._stop_event.set()

    def queue_audio(self, pcm_16k: bytes) -> None:
        if not self._connected:
            return
        try:
            self._send_queue.put_nowait(("audio", pcm_16k))
        except asyncio.QueueFull:
            pass

    def queue_audio_end(self) -> None:
        if not self._connected:
            return
        try:
            self._send_queue.put_nowait(("audio_end", None))
        except asyncio.QueueFull:
            pass

    def queue_permission_update(self, permission_level: str) -> None:
        if not self._connected:
            return
        try:
            self._send_queue.put_nowait(("context", f"[PERMISSION: {permission_level.upper()}]"))
        except asyncio.QueueFull:
            pass

    def queue_context(self, text: str) -> None:
        if not self._connected:
            return
        try:
            self._send_queue.put_nowait(("context", text))
        except asyncio.QueueFull:
            pass

    def queue_frame(self, jpeg_bytes: bytes, width: int, height: int, ui_context: str) -> None:
        if not self._connected:
            return
        try:
            self._send_queue.put_nowait(("frame", (jpeg_bytes, width, height, ui_context)))
        except asyncio.QueueFull:
            pass

    def queue_text(self, text: str) -> None:
        if not self._connected:
            return
        try:
            self._send_queue.put_nowait(("text", text))
        except asyncio.QueueFull:
            pass

    async def run(self) -> None:
        from google import genai
        from google.genai import types

        self._stop_event.clear()
        client = genai.Client(
            api_key=self.api_key,
            http_options={"api_version": "v1beta"},
        )

        fn_decls = []
        for raw in FUNCTION_DECLARATIONS:
            kwargs = {
                "name": raw["name"],
                "description": raw["description"],
                "parameters": raw["parameters"],
            }
            if hasattr(types, "Behavior"):
                kwargs["behavior"] = types.Behavior.BLOCKING
            fn_decls.append(types.FunctionDeclaration(**kwargs))

        user_clause = (
            f"\nThe user's name is **{self.settings.user_name.strip()}**. Address them naturally by name occasionally, and always by name when waking them up for an alarm."
            if self.settings.user_name.strip()
            else ""
        )
        system_with_perm = (
            f"{CROSS_SYSTEM_INSTRUCTION}{user_clause}\n\n"
            f"Initial permission level: **{self.settings.permission_level.upper()}**. "
            "Whenever a message says `[PERMISSION: ...]`, obey that permission level immediately."
        )

        config_kwargs: dict = {
            "response_modalities": ["AUDIO"],
            "speech_config": types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name=self.settings.voice_name,
                    ),
                ),
            ),
            "system_instruction": types.Content(
                parts=[types.Part(text=system_with_perm)],
            ),
            "tools": [types.Tool(function_declarations=fn_decls)],
        }
        # Snappy server-side VAD so replies start in < 1 second instead of stalling
        if hasattr(types, "RealtimeInputConfig") and hasattr(types, "AutomaticActivityDetection"):
            config_kwargs["realtime_input_config"] = types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(
                    start_of_speech_sensitivity=types.StartSensitivity.START_SENSITIVITY_HIGH,
                    end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_HIGH,
                    prefix_padding_ms=120,
                    silence_duration_ms=450,
                ),
            )
        if hasattr(types, "ContextWindowCompressionConfig") and hasattr(types, "SlidingWindow"):
            config_kwargs["context_window_compression"] = types.ContextWindowCompressionConfig(
                sliding_window=types.SlidingWindow(),
            )
        if hasattr(types, "AudioTranscriptionConfig"):
            config_kwargs["input_audio_transcription"] = types.AudioTranscriptionConfig()
            config_kwargs["output_audio_transcription"] = types.AudioTranscriptionConfig()

        config = types.LiveConnectConfig(**config_kwargs)

        try:
            self._on_status(f"Connecting to {self.settings.model_name}…")
            async with client.aio.live.connect(
                model=self.settings.model_name,
                config=config,
            ) as session:
                self._session = session
                self._connected = True
                self._on_status(f"Connected · {self.settings.voice_name}")

                sender = asyncio.create_task(self._sender_loop(types))
                receiver = asyncio.create_task(self._receiver_loop(types))
                stopper = asyncio.create_task(self._stop_event.wait())

                done, pending = await asyncio.wait(
                    {sender, receiver, stopper},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                for task in done:
                    if task is not stopper and task.exception():
                        raise task.exception()  # type: ignore[misc]
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            self._on_status(f"Disconnected: {exc}")
        finally:
            self._connected = False
            self._session = None

    async def _sender_loop(self, types) -> None:
        while not self._stop_event.is_set() and self._session is not None:
            try:
                kind, payload = await asyncio.wait_for(self._send_queue.get(), timeout=0.3)
            except asyncio.TimeoutError:
                continue

            if kind == "audio":
                pcm: bytes = payload  # type: ignore[assignment]
                self.budget.record_audio_pcm(len(pcm))
                await self._session.send_realtime_input(
                    audio=types.Blob(data=pcm, mime_type="audio/pcm;rate=16000"),
                )
            elif kind == "audio_end":
                await self._session.send_realtime_input(audio_stream_end=True)
            elif kind == "frame":
                jpeg, w, h, ui_ctx = payload  # type: ignore[misc]
                self.budget.record_image(w, h)
                await self._session.send_realtime_input(
                    video=types.Blob(data=jpeg, mime_type="image/jpeg"),
                )
                if ui_ctx:
                    self.budget.record_text(ui_ctx)
                    # Silent context update (turn_complete=False) so it never stalls audio turns
                    await self._session.send_client_content(
                        turns=[types.Content(role="user", parts=[types.Part(text=f"[SCREEN UI]\n{ui_ctx}")])],
                        turn_complete=False,
                    )
            elif kind == "context":
                text = str(payload)
                self.budget.record_text(text)
                await self._session.send_client_content(
                    turns=[types.Content(role="user", parts=[types.Part(text=text)])],
                    turn_complete=False,
                )
            elif kind == "text":
                text = str(payload)
                self.budget.record_text(text)
                await self._session.send_client_content(
                    turns=[types.Content(role="user", parts=[types.Part(text=text)])],
                    turn_complete=True,
                )

    async def _receiver_loop(self, types) -> None:
        assert self._session is not None
        # CRITICAL: google-genai's session.receive() yields ONE turn and exits after turn_complete!
        # Keep looping inside `while` so Cross stays connected across unlimited consecutive tasks.
        while not self._stop_event.is_set() and self._session is not None:
            received_any = False
            async for message in self._session.receive():
                received_any = True
                if self._stop_event.is_set():
                    break

                server_content = getattr(message, "server_content", None)
                if server_content is not None:
                    if getattr(server_content, "interrupted", False):
                        self._on_interrupt()
                    in_tr = getattr(server_content, "input_transcription", None)
                    if in_tr and getattr(in_tr, "text", None):
                        self._on_transcript_in(in_tr.text)
                    out_tr = getattr(server_content, "output_transcription", None)
                    if out_tr and getattr(out_tr, "text", None):
                        self._on_text_out(out_tr.text)
                    model_turn = getattr(server_content, "model_turn", None)
                    if model_turn and getattr(model_turn, "parts", None):
                        for part in model_turn.parts:
                            inline = getattr(part, "inline_data", None)
                            if inline and getattr(inline, "data", None):
                                rate = parse_pcm_rate(getattr(inline, "mime_type", None))
                                self._on_audio_chunk(inline.data, rate)
                            elif getattr(part, "text", None):
                                self._on_text_out(part.text)
                    if getattr(server_content, "turn_complete", False):
                        self._on_turn_complete()

                tool_call = getattr(message, "tool_call", None)
                if tool_call and getattr(tool_call, "function_calls", None):
                    responses = []
                    for fc in tool_call.function_calls:
                        cid = str(getattr(fc, "id", "") or "")
                        name = str(getattr(fc, "name", "") or "")
                        args = dict(getattr(fc, "args", None) or {})
                        result_dict = await self._on_tool_call(cid, name, args)
                        responses.append(
                            types.FunctionResponse(
                                id=cid,
                                name=name,
                                response=result_dict,
                            ),
                        )
                    if responses and self._session is not None:
                        await self._session.send_tool_response(function_responses=responses)
            if not received_any:
                break
