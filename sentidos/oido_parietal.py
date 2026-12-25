import asyncio
import json
import logging
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

from core import paths
from core.consentimiento import has_consent

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] LobeParietalOido: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("OidoParietal")

# How often to check for consent (or a mode change) while not listening.
CONSENT_POLL_SECONDS = 0.5

# Attempt to load optional speech recognition packages safely
sr = None
pyaudio = None
faster_whisper = None

try:
    import speech_recognition as sr
except ImportError:
    logger.warning("speech_recognition not installed. Running in mock mode.")

try:
    import pyaudio
except ImportError:
    logger.warning("pyaudio not installed. Running in mock mode.")

try:
    import faster_whisper
except ImportError:
    logger.warning("faster-whisper not installed. Running in mock mode.")


class OidoParietal:
    def __init__(self, host: str = "127.0.0.1", port: int = 5000, force_mock: bool = False):
        self.host = host
        self.port = port
        self.force_mock = force_mock
        self.model = None
        self.executor = ThreadPoolExecutor(max_workers=2)

        # Pause/resume control (set by system commands via broker)
        self.pausado = False

        self.input_device_index = None
        self.energy_threshold = 300
        self.dynamic_energy_threshold = True
        self.whisper_model = "tiny"

        self.load_config()

        # Why real listening cannot run (missing packages or model); None when it can. Never a silent mock.
        self.unavailable_reason: str | None = None
        if self.force_mock:
            logger.info("Oído Parietal initialized in MOCK mode (config/arranque.yaml).")
        else:
            self.load_model()

    def load_model(self):
        """Load Whisper, or set unavailable_reason. Does not touch the microphone."""
        missing = [
            name
            for name, module in (("SpeechRecognition", sr), ("PyAudio", pyaudio), ("faster-whisper", faster_whisper))
            if module is None
        ]
        if missing:
            self.unavailable_reason = (
                f"faltan paquetes: {', '.join(missing)}. Instálalos con `pip install {' '.join(missing)}`."
            )
            logger.error(f"Oído Parietal no puede escuchar: {self.unavailable_reason}")
            return
        try:
            logger.info(f"Loading local Whisper model ({self.whisper_model})...")
            self.model = faster_whisper.WhisperModel(self.whisper_model, device="cpu", compute_type="int8")
            logger.info("Whisper model loaded successfully.")
        except Exception as e:
            self.unavailable_reason = f"no se pudo cargar el modelo Whisper '{self.whisper_model}': {e}"
            logger.error(f"Oído Parietal no puede escuchar: {self.unavailable_reason}")

    def may_listen(self) -> bool:
        """The microphone is only opened in real mode and with the user's consent."""
        return not self.force_mock and has_consent("oido_parietal")

    async def announce_unavailable(self, writer):
        """Tell the HUD why listening is off instead of idling as if everything worked."""
        event = {
            "action": "publish",
            "topic": "canal.sistema.anuncios",
            "data": {"mensaje": f"[OÍDO] No puedo escuchar: {self.unavailable_reason}", "timestamp": time.time()},
        }
        writer.write((json.dumps(event) + "\n").encode("utf-8"))
        await writer.drain()

    def load_config(self):
        try:
            config_path = str(paths.config_path("hardware_interfaces.json"))
            if os.path.exists(config_path):
                with open(config_path, encoding="utf-8") as f:
                    cfg = json.load(f)
                oido_cfg = cfg.get("oido_activo", {})
                self.input_device_index = oido_cfg.get("input_device_index")
                self.energy_threshold = oido_cfg.get("energy_threshold", 300)
                self.dynamic_energy_threshold = oido_cfg.get("dynamic_energy_threshold", True)
                self.whisper_model = oido_cfg.get("whisper_model", "tiny")
                logger.info(
                    f"Loaded oido config: device={self.input_device_index}, threshold={self.energy_threshold}, model={self.whisper_model}"
                )
            else:
                self.input_device_index = None
                self.energy_threshold = 300
                self.dynamic_energy_threshold = True
                self.whisper_model = "tiny"
        except Exception as e:
            logger.warning(f"Failed to load oido config: {e}. Using defaults.")
            self.input_device_index = None
            self.energy_threshold = 300
            self.dynamic_energy_threshold = True
            self.whisper_model = "tiny"

    def transcribe_audio_sync(self, audio_data) -> str:
        """
        Synchronous transcription logic called inside the ThreadPoolExecutor.
        """
        try:
            # Write audio bytes to a temporary wav file
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
                temp_filename = f.name
                f.write(audio_data.get_wav_data())

            # Transcribe with Whisper
            segments, info = self.model.transcribe(temp_filename, beam_size=5)
            text_segments = [segment.text for segment in segments]
            text = " ".join(text_segments).strip()

            # Clean up temp file
            try:
                os.remove(temp_filename)
            except Exception:
                pass

            return text
        except Exception as e:
            logger.error(f"Error during audio transcription: {e}")
            return ""

    async def run_mock_loop(self, writer):
        """
        Simulates periodic voice commands from the user to verify broker event routing.
        """
        if "--mock" not in sys.argv:
            logger.info("[Oído Parietal] Running silent idle loop (no microphone hardware available).")
            while self.force_mock:
                await asyncio.sleep(CONSENT_POLL_SECONDS)
            return

        mock_commands = ["abre notepad", "corre un script de prueba", "hola vision, reporta el estado actual"]
        cmd_idx = 0

        while True:
            # If paused, skip mock dictation
            if self.pausado:
                await asyncio.sleep(0.5)
                continue

            await asyncio.sleep(12.0)
            command = mock_commands[cmd_idx]
            cmd_idx = (cmd_idx + 1) % len(mock_commands)

            logger.info(f"[Oído Parietal] (MOCK Dictation) Transcribed text: '{command}'")

            payload = {
                "action": "publish",
                "topic": "canal.sensorial.audio.transcripcion",
                "data": {"transcripcion": command, "timestamp": time.time(), "mock": True},
            }
            try:
                writer.write((json.dumps(payload) + "\n").encode("utf-8"))
                await writer.drain()
            except Exception as e:
                logger.error(f"Failed to publish mock transcription: {e}")
                raise

    async def reader_daemon(self, reader):
        """
        Background task that reads broker messages and processes system commands
        (like oido_toggle for pause/resume) without blocking the main loop.
        """
        try:
            while reader and not reader.at_eof():
                try:
                    line = await asyncio.wait_for(reader.readline(), timeout=5.0)
                except TimeoutError:
                    continue
                if not line:
                    break
                try:
                    event = json.loads(line.decode("utf-8").strip())
                except json.JSONDecodeError:
                    continue

                topic = event.get("topic")
                data = event.get("data", {})

                if topic == "canal.sistema.comando":
                    comando = data.get("comando")
                    accion = data.get("accion")
                    if comando == "oido":
                        if accion == "pausar":
                            self.pausado = True
                            logger.info("🎙️ Oído Parietal PAUSADO por comando de canal.sistema.comando.")
                        elif accion == "reanudar":
                            self.pausado = False
                            logger.info("🎙️ Oído Parietal REANUDADO por comando de canal.sistema.comando.")

                elif topic == "system":
                    action = data.get("action")
                    if action == "oido_toggle":
                        self.pausado = data.get("pausado", False)
                        estado = "PAUSADO" if self.pausado else "REANUDADO"
                        logger.info(f"🎙️ Oído Parietal {estado} por comando del sistema.")
                    elif action == "reload_hardware_config":
                        logger.info("🎙️ Oído Parietal: Recargando configuración de hardware...")
                        self.load_config()
                    elif action == "reload_arranque":
                        try:
                            from core.arranque import read_mock_flag

                            self.force_mock = read_mock_flag("oido_parietal") or ("--mock" in sys.argv)
                            logger.info(f"🎙️ Oído Parietal: Estado mock actualizado a {self.force_mock}")
                        except Exception as ex:
                            logger.warning(f"Failed to reload mock settings in Oido: {ex}")
        except Exception as e:
            logger.error(f"Reader daemon error: {e}")

    async def listen_loop(self, writer):
        """Capture and transcribe speech until consent is withdrawn or the sense switches to mock mode."""
        r = sr.Recognizer()
        r.energy_threshold = self.energy_threshold
        r.dynamic_energy_threshold = self.dynamic_energy_threshold
        mic = sr.Microphone(device_index=self.input_device_index)
        loop = asyncio.get_running_loop()

        def calibrate_sync():
            with mic as source:
                r.adjust_for_ambient_noise(source, duration=1.0)

        def listen_sync():
            with mic as source:
                return r.listen(source, timeout=1.0, phrase_time_limit=5.0)

        await loop.run_in_executor(self.executor, calibrate_sync)
        logger.info("Microphone listener calibrated. Starting listening loop...")

        while self.may_listen():
            # If paused, skip listening and just wait
            if self.pausado:
                await asyncio.sleep(0.5)
                continue

            logger.info("Listening for voice input...")
            try:
                # Use timeout so pause and consent can be checked between listen attempts
                audio = await loop.run_in_executor(self.executor, listen_sync)
            except sr.WaitTimeoutError:
                # No speech detected within timeout — just loop
                continue

            # Consent may have been withdrawn while recording: discard the audio.
            if audio is None or not self.may_listen():
                continue

            logger.info("Voice input captured. Transcribing...")

            # Run Whisper transcription in executor to keep event loop responsive
            text = await loop.run_in_executor(self.executor, self.transcribe_audio_sync, audio)

            if text and self.may_listen():
                logger.info(f"[Oído Parietal] Transcribed text: '{text}'")
                payload = {
                    "action": "publish",
                    "topic": "canal.sensorial.audio.transcripcion",
                    "data": {"transcripcion": text, "timestamp": time.time(), "mock": False},
                }
                writer.write((json.dumps(payload) + "\n").encode("utf-8"))
                await writer.drain()

        logger.info("Stopped listening: no consent or mock mode.")

    async def run(self):
        while True:
            try:
                logger.info("Connecting to event broker...")
                reader, writer = await asyncio.open_connection(self.host, self.port)
                logger.info("Connected to event broker.")

                # Subscribe to system commands
                subscribe_msg = (
                    json.dumps({"action": "subscribe", "topics": ["system", "canal.sistema.comando"]}) + "\n"
                )
                writer.write(subscribe_msg.encode("utf-8"))
                await writer.drain()

                # Start background reader daemon to intercept system commands
                asyncio.create_task(self.reader_daemon(reader))

                announced = False
                while True:
                    if self.force_mock:
                        await self.run_mock_loop(writer)
                    elif self.unavailable_reason:
                        # Stay connected for reload/shutdown commands, but never pretend to listen.
                        if not announced:
                            await self.announce_unavailable(writer)
                            announced = True
                        await asyncio.sleep(1)
                    elif self.model is None:
                        # Started in mock mode and was switched to real afterwards.
                        await asyncio.get_running_loop().run_in_executor(self.executor, self.load_model)
                    elif self.may_listen():
                        await self.listen_loop(writer)
                    else:
                        await asyncio.sleep(CONSENT_POLL_SECONDS)

            except Exception as e:
                logger.error(f"Error in OidoParietal loop: {e}. Reconnecting in 5 seconds...")
                await asyncio.sleep(5)


if __name__ == "__main__":
    mock_flag = "--mock" in sys.argv
    oido = OidoParietal(force_mock=mock_flag)
    try:
        asyncio.run(oido.run())
    except KeyboardInterrupt:
        logger.info("Oído Parietal stopped.")
