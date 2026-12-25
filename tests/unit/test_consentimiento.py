"""The senses must not touch the screen, camera or microphone until the user accepts."""

import asyncio
import json
from types import SimpleNamespace

import pytest

import sentidos.oido_parietal as oido_module
import sentidos.vision_parietal as vision_module
from core import consentimiento
from sentidos.oido_parietal import OidoParietal
from sentidos.vision_parietal import VisionParietal

VISION, OIDO = "vision_parietal", "oido_parietal"


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("VISION_DATA_DIR", str(tmp_path))
    for module in (vision_module, oido_module):
        monkeypatch.setattr(module, "CONSENT_POLL_SECONDS", 0.01)
    return tmp_path


class FakeReader:
    def at_eof(self):
        return True


class FakeWriter:
    def __init__(self):
        self.events = []

    def write(self, data: bytes):
        self.events.append(json.loads(data.decode("utf-8")))

    async def drain(self):
        pass

    def topics(self):
        return [e.get("topic") for e in self.events]


async def _wait_until(condition, timeout=3.0):
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


@pytest.fixture
def running(monkeypatch):
    """Runs a sense against a fake broker connection; returns the writer it publishes to."""
    writer, tasks = FakeWriter(), []

    async def connect(host, port):
        return FakeReader(), writer

    def start(sense):
        monkeypatch.setattr(asyncio, "open_connection", connect)
        tasks.append(asyncio.create_task(sense.run()))
        return writer

    yield start
    for task in tasks:
        task.cancel()


# --- Stored decision --------------------------------------------------------


def test_nothing_is_accepted_by_default():
    assert consentimiento.read_consent() == {}
    assert consentimiento.has_consent(VISION) is False


def test_only_an_accepted_sense_has_consent():
    consentimiento.write_consent([VISION], consentimiento.ACCEPTED)
    consentimiento.write_consent([OIDO], consentimiento.DENIED)

    assert consentimiento.has_consent(VISION) is True
    assert consentimiento.has_consent(OIDO) is False


@pytest.mark.parametrize("content", ["", "{broken", "[]", '{"vision_parietal": true}'])
def test_an_unreadable_decision_is_not_consent(content):
    consentimiento.consent_file().write_text(content, encoding="utf-8")

    assert consentimiento.has_consent(VISION) is False


def test_reset_forgets_the_previous_run():
    consentimiento.write_consent([VISION, OIDO], consentimiento.ACCEPTED)

    consentimiento.reset_consent()
    consentimiento.reset_consent()  # nothing stored: still fine

    assert consentimiento.has_consent(VISION) is False


@pytest.mark.asyncio
async def test_orchestrator_forgets_old_consent_before_any_service_starts(monkeypatch):
    from core.orchestrator import BrainstemOrchestrator

    consentimiento.write_consent([VISION], consentimiento.ACCEPTED)
    seen = []

    class StopError(Exception):
        pass

    def first_service(*args, **kwargs):
        seen.append(consentimiento.has_consent(VISION))
        raise StopError

    monkeypatch.setattr("core.orchestrator.Amigdala", first_service)
    with pytest.raises(StopError):
        await BrainstemOrchestrator(enable_tcp_bridge=False).start()

    assert seen == [False]


@pytest.mark.asyncio
async def test_watchdog_forgets_old_consent_before_any_service_starts(monkeypatch):
    from core.main import BrainstemWatchdog

    consentimiento.write_consent([VISION], consentimiento.ACCEPTED)
    seen = []

    async def supervise(self, *args, **kwargs):
        seen.append(consentimiento.has_consent(VISION))

    async def no_health(self):
        pass

    monkeypatch.setattr(BrainstemWatchdog, "supervise_service", supervise)
    monkeypatch.setattr(BrainstemWatchdog, "write_health_status", no_health)
    task = asyncio.create_task(BrainstemWatchdog().start())
    await _wait_until(lambda: seen, timeout=10)
    task.cancel()

    assert not any(seen)


# --- Vision -----------------------------------------------------------------


@pytest.fixture
def vision(monkeypatch):
    from PIL import Image

    monkeypatch.setattr(vision_module.mss, "mss", lambda: SimpleNamespace(monitors=[{}, {}]))
    sense = VisionParietal()
    sense.interval = 0.01
    sense.grabs = 0

    def grab():
        sense.grabs += 1
        return Image.new("RGB", (4, 4), color=(sense.grabs * 60 % 256, 0, 0))

    monkeypatch.setattr(sense, "capture_screenshot", grab)
    return sense


@pytest.mark.asyncio
async def test_vision_does_not_capture_while_consent_is_pending(vision, running):
    writer = running(vision)
    await asyncio.sleep(0.2)

    assert vision.grabs == 0
    assert "canal.sensorial.vision" not in writer.topics()


@pytest.mark.asyncio
async def test_vision_captures_after_accepting_and_stops_after_denying(vision, running):
    writer = running(vision)
    consentimiento.write_consent([VISION], consentimiento.ACCEPTED)
    await _wait_until(lambda: "canal.sensorial.vision" in writer.topics())

    camera = SimpleNamespace(released=False)
    camera.release = lambda: setattr(camera, "released", True)
    vision.cap = camera
    consentimiento.write_consent([VISION], consentimiento.DENIED)
    await _wait_until(lambda: camera.released)
    grabs = vision.grabs
    await asyncio.sleep(0.2)

    assert vision.grabs == grabs


@pytest.mark.asyncio
async def test_vision_drops_a_frame_captured_while_consent_was_revoked(vision, running, monkeypatch):
    consentimiento.write_consent([VISION], consentimiento.ACCEPTED)
    grab = vision.capture_screenshot

    def grab_and_revoke():
        consentimiento.write_consent([VISION], consentimiento.DENIED)
        return grab()

    monkeypatch.setattr(vision, "capture_screenshot", grab_and_revoke)
    writer = running(vision)
    await _wait_until(lambda: vision.grabs)
    await asyncio.sleep(0.1)

    assert "canal.sensorial.vision" not in writer.topics()


@pytest.mark.asyncio
async def test_mock_vision_needs_no_consent(vision, running):
    vision.force_mock = True
    writer = running(vision)

    await _wait_until(lambda: "canal.sensorial.vision" in writer.topics())


# --- Hearing ----------------------------------------------------------------


@pytest.fixture
def microphone(monkeypatch):
    """Fake speech packages. `opened` counts how many times the microphone was opened."""
    state = SimpleNamespace(opened=0, on_listen=lambda: None)

    class Microphone:
        def __init__(self, device_index=None):
            pass

        def __enter__(self):
            state.opened += 1
            return self

        def __exit__(self, *exc):
            pass

    class WaitTimeoutError(Exception):
        pass

    class Recognizer:
        def adjust_for_ambient_noise(self, source, duration):
            pass

        def listen(self, source, timeout, phrase_time_limit):
            state.on_listen()
            return "audio"

    fake_sr = SimpleNamespace(Microphone=Microphone, Recognizer=Recognizer, WaitTimeoutError=WaitTimeoutError)
    monkeypatch.setattr(oido_module, "sr", fake_sr)
    monkeypatch.setattr(oido_module, "pyaudio", object())
    monkeypatch.setattr(oido_module, "faster_whisper", SimpleNamespace(WhisperModel=lambda *a, **k: object()))
    monkeypatch.setattr(OidoParietal, "transcribe_audio_sync", lambda self, audio: "hola")
    return state


TRANSCRIPT = "canal.sensorial.audio.transcripcion"


@pytest.mark.asyncio
async def test_hearing_does_not_open_the_microphone_while_consent_is_pending(microphone, running):
    writer = running(OidoParietal())
    await asyncio.sleep(0.2)

    assert microphone.opened == 0
    assert TRANSCRIPT not in writer.topics()


@pytest.mark.asyncio
async def test_hearing_listens_after_accepting_and_stops_after_denying(microphone, running):
    writer = running(OidoParietal())
    consentimiento.write_consent([OIDO], consentimiento.ACCEPTED)
    await _wait_until(lambda: TRANSCRIPT in writer.topics())

    consentimiento.write_consent([OIDO], consentimiento.DENIED)
    await asyncio.sleep(0.1)
    opened = microphone.opened
    await asyncio.sleep(0.2)

    assert microphone.opened == opened


@pytest.mark.asyncio
async def test_hearing_discards_audio_recorded_while_consent_was_revoked(microphone, running):
    consentimiento.write_consent([OIDO], consentimiento.ACCEPTED)
    microphone.on_listen = lambda: consentimiento.write_consent([OIDO], consentimiento.DENIED)
    writer = running(OidoParietal())
    await _wait_until(lambda: microphone.opened >= 2)  # noise calibration, then one listen
    await asyncio.sleep(0.1)

    assert TRANSCRIPT not in writer.topics()


@pytest.mark.asyncio
async def test_accepting_activates_hearing_that_started_in_mock_mode(microphone, running):
    """A denial persists as mock mode, so the next run starts mocked; accepting must not need a restart."""
    oido = OidoParietal(force_mock=True)
    writer = running(oido)
    await asyncio.sleep(0.05)

    consentimiento.write_consent([OIDO], consentimiento.ACCEPTED)
    oido.force_mock = False  # what reload_arranque does

    await _wait_until(lambda: TRANSCRIPT in writer.topics())
