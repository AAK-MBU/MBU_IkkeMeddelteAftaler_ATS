"""Opsamling af UI-tilstand (screenshot og UI Automation-træ) når robotten fejler i Solteq Tand.

Filerne gemmes i ``config.DIAGNOSTICS_PATH`` på robotmaskinen, og en kort
oversigt over Solteq Tands vinduer skrives til loggen. Filerne kan indeholde
patientoplysninger og slettes automatisk efter ``config.DIAGNOSTICS_MAX_AGE_DAYS`` dage.
"""

import logging
import os
import threading
import time
from datetime import datetime

import uiautomation as auto
from PIL import ImageGrab

from helpers import config

logger = logging.getLogger(__name__)

APP_PROCESS_NAME = "TMTand.exe"


def capture_ui_state(label: str) -> None:
    """Gem screenshot og UI Automation-træ for Solteq Tand og log en oversigt over vinduerne.

    Funktionen rejser aldrig exceptions, så den kan kaldes fra fejlhåndtering.

    Args:
        label (str): Kort navn på situationen, som indgår i filnavnene.
    """
    try:
        os.makedirs(config.DIAGNOSTICS_PATH, exist_ok=True)
        _delete_old_files(config.DIAGNOSTICS_PATH)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")  # noqa: DTZ005
        base = os.path.join(config.DIAGNOSTICS_PATH, f"{stamp}_{label}")
    except Exception as e:  # pylint: disable=broad-except
        logger.warning(f"Diagnostik: kunne ikke klargøre mappen: {e}")
        return

    try:
        ImageGrab.grab().save(f"{base}.png", format="PNG")
        logger.info(f"Diagnostik: screenshot gemt i {base}.png")
    except Exception as e:  # pylint: disable=broad-except
        logger.warning(f"Diagnostik: kunne ikke tage screenshot: {e}")

    summary: list[str] = []
    tree: list[str] = []
    worker = threading.Thread(
        target=_describe_ui_in_thread, args=(summary, tree), daemon=True
    )
    worker.start()
    worker.join(timeout=config.DIAGNOSTICS_TIMEOUT)
    if worker.is_alive():
        # Tråden kan hænge i et UI Automation-kald til en app der ikke svarer.
        # Den er en daemon-tråd, så den forhindrer ikke processen i at afslutte.
        summary.append(
            f"UI-træet blev ikke færdigt inden for {config.DIAGNOSTICS_TIMEOUT} sekunder "
            "(Solteq Tand svarer muligvis ikke). Resultatet er ufuldstændigt."
        )

    try:
        with open(f"{base}.txt", "w", encoding="utf-8") as f:
            f.write("\n".join(list(summary) + ["", "UI Automation-træ:"] + list(tree)))
        logger.info("Diagnostik: UI-tilstand\n" + "\n".join(summary))
        logger.info(f"Diagnostik: UI-træ gemt i {base}.txt")
    except Exception as e:  # pylint: disable=broad-except
        logger.warning(f"Diagnostik: kunne ikke gemme UI-træet: {e}")


def _describe_ui_in_thread(summary: list[str], tree: list[str]) -> None:
    """Kør ``_describe_ui`` med COM initialiseret i den aktuelle tråd."""
    try:
        with auto.UIAutomationInitializerInThread():
            _describe_ui(summary, tree)
    except Exception as e:  # pylint: disable=broad-except
        summary.append(f"Fejl under læsning af UI-træet: {e}")


def _describe_ui(summary: list[str], tree: list[str]) -> None:
    """Fyld ``summary`` med en kort oversigt og ``tree`` med et træ over Solteq Tands vinduer.

    Listerne fyldes løbende, så et delvist resultat kan bruges hvis læsningen
    afbrydes. Gennemgangen af træet stopper efter ``config.DIAGNOSTICS_MAX_NODES``
    elementer eller ``config.DIAGNOSTICS_TIMEOUT`` sekunder.
    """
    deadline = time.monotonic() + config.DIAGNOSTICS_TIMEOUT
    foreground = _safe(auto.GetForegroundControl)
    summary.append(f"Forgrundsvindue: {_describe(foreground)}")
    focused = _safe(auto.GetFocusedControl)
    summary.append(f"Fokuseret element: {_describe(focused)}")

    app_pids = _app_process_ids()
    app_windows = [
        w
        for w in _safe(auto.GetRootControl().GetChildren, default=[])
        if _safe(lambda w=w: w.ProcessId) in app_pids
    ]
    summary.append(f"Topniveau-vinduer i {APP_PROCESS_NAME}: {len(app_windows)}")
    for window in app_windows:
        summary.append(f"  - {_describe(window)}")
        for child in _safe(window.GetChildren, default=[]):
            if _safe(lambda c=child: c.ControlTypeName) == "WindowControl":
                summary.append(f"      underliggende vindue: {_describe(child)}")

    patient_windows = [
        w for w in app_windows if _safe(lambda w=w: w.AutomationId) == "FormPatient"
    ]
    summary.append(f"Antal FormPatient-vinduer på topniveau: {len(patient_windows)}")

    nodes_left = [config.DIAGNOSTICS_MAX_NODES]
    for window in app_windows:
        _walk(window, 0, tree, nodes_left, deadline)
    if nodes_left[0] <= 0 or time.monotonic() > deadline:
        tree.append("... afkortet (grænse for antal elementer eller tid nået)")


def _walk(
    control, depth: int, lines: list[str], nodes_left: list[int], deadline: float
) -> None:
    """Tilføj control og dens børn til ``lines`` ned til ``config.DIAGNOSTICS_MAX_DEPTH``."""
    if nodes_left[0] <= 0 or time.monotonic() > deadline:
        return
    nodes_left[0] -= 1
    lines.append("  " * depth + _describe(control))
    if depth >= config.DIAGNOSTICS_MAX_DEPTH:
        return
    for child in _safe(control.GetChildren, default=[]):
        _walk(child, depth + 1, lines, nodes_left, deadline)


def _describe(control) -> str:
    """Én linje med de UI Automation-egenskaber der bruges til at genkende et element."""
    if control is None:
        return "<ingen>"
    fields = {
        "type": _safe(lambda: control.ControlTypeName),
        "name": _safe(lambda: control.Name),
        "id": _safe(lambda: control.AutomationId),
        "class": _safe(lambda: control.ClassName),
        "enabled": _safe(lambda: control.IsEnabled),
        "offscreen": _safe(lambda: control.IsOffscreen),
        "pid": _safe(lambda: control.ProcessId),
    }
    return " ".join(f"{k}={v!r}" for k, v in fields.items())


def _app_process_ids() -> set[int]:
    """Proces-id'er for kørende Solteq Tand-processer."""
    ids = set()
    for window in _safe(auto.GetRootControl().GetChildren, default=[]):
        if _safe(lambda w=window: w.AutomationId) in ("FormFront", "FormPatient"):
            pid = _safe(lambda w=window: w.ProcessId)
            if pid:
                ids.add(pid)
    return ids


def _safe(func, default=None):
    """Kald ``func`` og returner ``default`` hvis UI Automation fejler."""
    try:
        return func()
    except Exception as e:  # pylint: disable=broad-except
        return default if default is not None else f"<fejl: {e}>"


def _delete_old_files(path: str) -> None:
    """Slet diagnosefiler der er ældre end ``config.DIAGNOSTICS_MAX_AGE_DAYS`` dage."""
    cutoff = time.time() - config.DIAGNOSTICS_MAX_AGE_DAYS * 24 * 3600
    for name in os.listdir(path):
        file_path = os.path.join(path, name)
        try:
            if os.path.isfile(file_path) and os.path.getmtime(file_path) < cutoff:
                os.remove(file_path)
        except OSError:
            pass
