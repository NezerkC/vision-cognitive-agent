# PyInstaller spec for the Vision OS backend (one-folder build, console app).
# Build with packaging/build_backend.ps1; output lands in dist/vision-backend/.
#
# The frozen binary always runs the in-process orchestrator (core.main.cli). Read-only resources
# are bundled under sys._MEIPASS (core.paths.resource_dir()); everything written goes to
# core.paths.data_dir() (VISION_DATA_DIR or %APPDATA%\VisionOS).

from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 - SPECPATH is injected by PyInstaller

PROJECT_PACKAGES = ("core", "cognitivo", "sentidos", "memoria", "daemons")


def _is_runtime_module(name: str) -> bool:
    """Skip ad-hoc test scripts that live next to runtime modules (e.g. core/test_phase7.py)."""
    return not name.rsplit(".", 1)[-1].startswith("test_")


def _files(folder: str, pattern: str = "*") -> list[tuple[str, str]]:
    """(source, dest_dir) pairs for the files directly inside ROOT/folder, skipping dotfiles."""
    return [
        (str(path), folder)
        for path in sorted((ROOT / folder).glob(pattern))
        if path.is_file() and not path.name.startswith(".")
    ]


datas = [
    # Seed configuration copied into the writable data dir on first run (core.paths.ensure_seeded).
    *_files("config"),
    # Web HUD served by the gateway at /, /graph, /models and /gui (sentidos/sistema_periferico.py).
    *_files("gui"),
    # Bundled skill scripts; core.paths.skill_exists() checks for them as files under resource_dir().
    *_files("cognitivo/skills", "*.py"),
]

hiddenimports = [
    # Project modules, including those only referenced lazily or by string.
    *(m for pkg in PROJECT_PACKAGES for m in collect_submodules(pkg, filter=_is_runtime_module)),
    "cognitivo.skills.sistema_emocional",
    "cognitivo.skills.websearch_tool",
    # langchain_community.document_loaders resolves classes lazily through a name -> module map.
    "langchain_community.document_loaders.csv_loader",
    "langchain_community.document_loaders.pdf",
    "langchain_community.document_loaders.text",
    # pyttsx3 imports its platform driver by name.
    "pyttsx3.drivers",
    "pyttsx3.drivers.sapi5",
    # uvicorn picks loop/protocol/lifespan implementations by string (the contrib hook covers most).
    *collect_submodules("uvicorn"),
]

# Heavy or unused packages present in the dev venv. Without torch, BGEM3Embedder runs this build in lexical
# mode and records it in embedder.json (memoria.lancedb_manager.neural_embeddings_available).
excludes = [
    "torch",
    "torchvision",
    "torchaudio",
    "transformers",
    "tokenizers",
    "safetensors",
    "sympy",
    "numba",
    "llvmlite",
    "umap",
    "pynndescent",
    "sklearn",
    "scipy",
    "matplotlib",
    "litellm",
    "tkinter",
    "IPython",
    "pytest",
    "_pytest",
]

a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "vision_backend_entry.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="vision-backend",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="vision-backend",
)
