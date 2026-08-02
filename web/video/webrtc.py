"""WebRTC video streaming via aiortc, bridged into Flask-SocketIO (threading).

aiortc is asyncio-native; Flask-SocketIO here runs ``async_mode='threading'``.
The bridge is one dedicated asyncio loop thread owned by :class:`WebRTCManager`.
Everything aiortc touches lives on that loop. Only two primitives cross the
thread boundary:

* ``loop.call_soon_threadsafe`` -- the camera thread notifying "new frame",
* ``asyncio.run_coroutine_threadsafe`` -- SocketIO handler threads driving
  offer/answer signaling and peer teardown.

Signaling is non-trickle on both sides (LAN, host candidates only): the browser
waits for its own ICE gathering to complete before sending the offer, and
aiortc's ``setLocalDescription`` completes gathering before we read the answer.
Three SocketIO events: ``webrtc_offer`` (client->server), ``webrtc_answer``
(server->client), ``webrtc_close`` (either way).
"""
from __future__ import annotations

import asyncio
import logging
import threading

import av
from aiortc import RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import VideoStreamTrack

logger = logging.getLogger(__name__)


class FrameSource:
    """Latest-frame mailbox shared between the camera thread and video tracks.

    The camera thread calls :meth:`push` (thread-safe). Each track registers its
    own :class:`asyncio.Event` so a push wakes *every* viewer -- a single shared
    Event would let one track's ``clear()`` starve another.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop):
        self._loop = loop
        self._lock = threading.Lock()
        self._frame = None
        self._events: set[asyncio.Event] = set()

    def register(self, event: asyncio.Event) -> None:
        self._events.add(event)

    def unregister(self, event: asyncio.Event) -> None:
        self._events.discard(event)

    def push(self, frame_bgr) -> None:
        """Called from the camera thread with a BGR ndarray."""
        with self._lock:
            self._frame = frame_bgr
        self._loop.call_soon_threadsafe(self._wake_all)

    def _wake_all(self) -> None:
        # Runs on the loop thread.
        for ev in self._events:
            ev.set()

    def latest(self):
        with self._lock:
            return self._frame


class CameraVideoTrack(VideoStreamTrack):
    """A recvonly-facing track that emits the latest camera frame on demand."""

    kind = "video"

    def __init__(self, source: FrameSource):
        super().__init__()
        self._source = source
        self._event = asyncio.Event()
        source.register(self._event)

    async def recv(self):
        # Wait until a fresh frame is available, pacing output to input.
        await self._event.wait()
        self._event.clear()
        frame_bgr = self._source.latest()
        if frame_bgr is None:
            # Shouldn't happen (event only fires after a push), but be safe.
            await asyncio.sleep(0.01)
            frame_bgr = self._source.latest()

        pts, time_base = await self.next_timestamp()
        video_frame = av.VideoFrame.from_ndarray(frame_bgr, format="bgr24")
        video_frame.pts = pts
        video_frame.time_base = time_base
        return video_frame

    def stop(self):
        self._source.unregister(self._event)
        super().stop()


class WebRTCManager:
    """Owns the aiortc asyncio loop thread and all peer connections."""

    def __init__(self, socketio):
        self.socketio = socketio
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._run_loop, daemon=True, name="webrtc-loop"
        )
        self._thread.start()
        self.source = FrameSource(self.loop)
        self.pcs: dict[str, RTCPeerConnection] = {}
        self._tracks: dict[str, CameraVideoTrack] = {}
        self._fallback_sids: set[str] = set()

    def _run_loop(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    # -- camera thread entry point ----------------------------------------
    def push_frame(self, frame_bgr) -> None:
        self.source.push(frame_bgr)

    def fallback_wanted(self) -> bool:
        """True if any client has requested the base64 fallback transport."""
        return bool(self._fallback_sids)

    # -- signaling (called from SocketIO handler threads) -----------------
    def handle_offer(self, sid: str, sdp: str, type_: str) -> dict:
        fut = asyncio.run_coroutine_threadsafe(
            self._offer(sid, sdp, type_), self.loop
        )
        return fut.result(timeout=10)

    async def _offer(self, sid: str, sdp: str, type_: str) -> dict:
        # Replace any prior pc for this sid.
        await self._close(sid)

        pc = RTCPeerConnection()
        self.pcs[sid] = pc
        track = CameraVideoTrack(self.source)
        self._tracks[sid] = track
        pc.addTrack(track)

        @pc.on("connectionstatechange")
        async def on_state_change():
            logger.info("WebRTC[%s] state: %s", sid, pc.connectionState)
            if pc.connectionState in ("failed", "closed", "disconnected"):
                await self._close(sid)

        await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type=type_))
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)  # completes ICE gathering
        # A client on WebRTC no longer needs the base64 fallback.
        self._fallback_sids.discard(sid)
        return {
            "sdp": pc.localDescription.sdp,
            "type": pc.localDescription.type,
        }

    def close_peer(self, sid: str) -> None:
        asyncio.run_coroutine_threadsafe(self._close(sid), self.loop)

    async def _close(self, sid: str) -> None:
        pc = self.pcs.pop(sid, None)
        track = self._tracks.pop(sid, None)
        if track is not None:
            track.stop()
        if pc is not None:
            await pc.close()

    def request_fallback(self, sid: str) -> None:
        self._fallback_sids.add(sid)
        self.close_peer(sid)

    def drop_client(self, sid: str) -> None:
        self._fallback_sids.discard(sid)
        self.close_peer(sid)

    def shutdown(self) -> None:
        async def _close_all():
            for sid in list(self.pcs.keys()):
                await self._close(sid)
        try:
            fut = asyncio.run_coroutine_threadsafe(_close_all(), self.loop)
            fut.result(timeout=5)
        except Exception:  # noqa: BLE001
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)


def register_signaling(socketio, ctx):
    """Register the WebRTC SocketIO signaling handlers."""
    from flask import request

    @socketio.on("webrtc_offer")
    def _on_offer(data):
        if ctx.webrtc is None:
            return
        try:
            answer = ctx.webrtc.handle_offer(
                request.sid, data["sdp"], data["type"]
            )
            socketio.emit("webrtc_answer", answer, to=request.sid)
        except Exception as e:  # noqa: BLE001
            logger.error("WebRTC offer failed for %s: %s", request.sid, e)
            socketio.emit("webrtc_failed", {"reason": str(e)}, to=request.sid)

    @socketio.on("webrtc_close")
    def _on_close():
        if ctx.webrtc is not None:
            ctx.webrtc.close_peer(request.sid)

    @socketio.on("camera_transport")
    def _on_transport(data):
        if ctx.webrtc is None:
            return
        if data.get("mode") == "fallback":
            ctx.webrtc.request_fallback(request.sid)
