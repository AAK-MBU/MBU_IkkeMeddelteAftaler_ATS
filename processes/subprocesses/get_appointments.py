"""Module for functions related to retrieving appointments for the queue"""

import calendar
import json
import logging
import re
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import uiautomation as auto
from mbu_dev_shared_components.solteqtand.application import SolteqTandApp

from helpers import config
from processes.application_handler import get_app

logger = logging.getLogger(__name__)

DANISH_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "maj": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "okt": 10,
    "nov": 11,
    "dec": 12,
}


class DateNotSetError(Exception):
    """Rejses når en dato i aftalebogen ikke kan sættes eller verificeres."""


def get_appointments():
    """Get appointmets of ikke meddelte aftaler"""

    solteq_app = get_app()

    # Open view with list of appointments
    logger.info("Åbner aftalebog")
    solteq_app.open_from_main_menu(menu_item="Aftalebog")

    solteq_app.open_tab("Oversigt")

    # Set dates, clinic and status to get correct appointments
    logger.info("Sætter dato")
    start_date, end_date = get_start_end_dates()
    logger.info(f"{start_date.strftime('%d/%m-%Y')}-{end_date.strftime('%d/%m-%Y')}")

    # Fra-datoen tastes år først og til-datoen dag først. Så flytter hvert
    # mellemtrin perioden mod en tom eller kort periode, og Solteq Tand skal
    # ikke indlæse fx et helt års aftaler, mens datoen tastes ved årsskifte.
    set_date_in_picker(
        solteq_app, "DateTimePickerFromDate", start_date, year_first=True
    )
    set_date_in_picker(solteq_app, "DateTimePickerToDate", end_date, year_first=False)

    logger.info("Datoer er sat korrekt")

    solteq_app.pick_appointment_types_aftalebog(appointment_types="Ikke meddelt aftale")

    logger.info("'Ikke meddelt aftale' valgt")

    solteq_app.pick_clinic_aftalebog(clinic="Aarhus Tandregulering")

    # Retrieve appointments in view
    logger.info("Henter aftaler")

    appointments = solteq_app.get_appointments_aftalebog(
        close_after=True, headers_to_keep=["Navn", "Cpr", "Aftaletype"]
    )

    if len(appointments) > 0:
        list_keys = list(appointments.keys())
        list_values = list(appointments.values())

        # Remove appointments with no name (seemingly notes put in the aftalebog...)
        popped = [
            appointments.pop(list_keys[j])
            for j, v in enumerate(list_values)
            if '"Navn": " "' in json.dumps(v)
        ]

        logger.info(f"{len(popped)} aftaler uden navn fjernet fra listen")
        logger.info(f"{len(appointments)} aftaler hentet")

    return appointments


def get_start_end_dates() -> tuple[datetime, datetime]:
    """Function to get start and end dates for period to handle.
    If today is between the 1st and 15th, then 1st to 15th of next month is selected.
    If today is after the 15th, then 16th to end of next month is selected"""
    # Get the current date
    current_date = datetime.now(tz=ZoneInfo("Europe/Copenhagen"))

    # Check if the current day of the month is between 1 and 15 (not including. Allowing for cron to run on 3rd specific weekday of month)
    if config.MONTH_START <= current_date.day < config.MONTH_MID:
        # Set start_date to 1st of next month
        start_date = current_date.replace(day=config.MONTH_START) + timedelta(
            days=calendar.monthrange(current_date.year, current_date.month)[1]
        )
        # Set end_date to 15th of next month
        end_date = start_date.replace(day=config.MONTH_MID)
    else:
        # Set start_date to 16th of next month
        start_date = current_date.replace(day=config.MONTH_MID + 1) + timedelta(
            days=calendar.monthrange(current_date.year, current_date.month)[1]
        )
        # Set end_date to end of next month
        end_date = start_date.replace(
            day=calendar.monthrange(start_date.year, start_date.month)[1]
        )

    return start_date, end_date


def set_date_in_picker(
    solteq_app: SolteqTandApp,
    automation_id: str,
    target: datetime,
    year_first: bool,
) -> None:
    """Indtast en dato i en datovælger i aftalebogens oversigt og vent på at den slår igennem.

    Feltet har felterne dag, måned og år og antages at have dagfeltet valgt,
    når det får fokus. Datoen tastes enten som år, måned, dag (``year_first``)
    eller dag, måned, år. Solteq Tand genindlæser aftalebogen ved hver
    ændring af et felt, og imens afviser den
    UI Automation-kald (COMError) eller viser en mellemliggende dato. Derfor
    læses feltet igen, indtil det viser den indtastede dato, eller
    ``config.DATE_SET_TIMEOUT`` sekunder er gået.

    Args:
        solteq_app (SolteqTandApp): Solteq Tand-instansen med aftalebogen åben.
        automation_id (str): AutomationId på datovælgeren, fx "DateTimePickerFromDate".
        target (datetime): Datoen der skal indtastes.
        year_first (bool): Tast år, måned, dag i stedet for dag, måned, år.

    Raises:
        DateNotSetError: Hvis feltet ikke viser den indtastede dato inden for tidsgrænsen.
    """
    picker = solteq_app.wait_for_control(
        control_type=auto.PaneControl,
        search_params={"AutomationId": automation_id},
        search_depth=7,
    )
    if year_first:
        keys = (
            f"{{right}}{{right}}{target.year}{{left}}{target.month}"
            f"{{left}}{target.day}{{right}}"
        )
    else:
        keys = f"{target.day}{{right}}{target.month}{{right}}{target.year}"
    picker.SendKeys(keys)

    started = time.monotonic()
    deadline = started + config.DATE_SET_TIMEOUT
    read_errors = 0
    last_value = None

    while time.monotonic() < deadline:
        time.sleep(config.DATE_READ_DELAY)
        try:
            value = picker.Name
        except Exception as e:  # pylint: disable=broad-except
            read_errors += 1
            if read_errors == 1:
                logger.info(
                    f"{automation_id} kan ikke læses endnu, Solteq Tand opdaterer "
                    f"sandsynligvis aftalebogen ({e}). Venter."
                )
            continue

        if not value.strip():
            # Tom værdi ses mens feltet opdateres.
            continue

        actual = parse_danish_date(value)
        if actual is None:
            # Ukendt visningsformat: datoen kan ikke verificeres, men indtastningen er sket.
            logger.warning(
                f"Kunne ikke fortolke værdien '{value}' i {automation_id}. "
                f"Fortsætter uden verifikation af {target:%d-%m-%Y}."
            )
            return

        if actual == target.date():
            logger.info(
                f"{automation_id} sat til {actual:%d-%m-%Y} efter "
                f"{time.monotonic() - started:.0f} sekunder ({read_errors} mislykkede læsninger)"
            )
            return

        if value != last_value:
            logger.info(
                f"{automation_id} viser {actual:%d-%m-%Y}, venter på {target:%d-%m-%Y}"
            )
            last_value = value

    shown = f"viser '{last_value}'" if last_value else "kunne ikke læses"
    raise DateNotSetError(
        f"{automation_id} {shown} efter {config.DATE_SET_TIMEOUT} sekunder, "
        f"men {target:%d-%m-%Y} blev indtastet ({read_errors} mislykkede læsninger)."
    )


def parse_danish_date(value: str) -> date | None:
    """Fortolk en dato som Solteq Tands datovælger viser den.

    Understøtter dansk langt format ("1. januar 2027", evt. med ugedag foran)
    og numerisk format ("01-01-2027", "01.01.2027", "01/01/2027").

    Returns:
        date | None: Den fortolkede dato, eller None hvis formatet er ukendt.
    """
    text = value.strip().lower()

    numeric = re.search(r"(\d{1,2})[-./](\d{1,2})[-./](\d{4})", text)
    if numeric:
        day, month, year = (int(g) for g in numeric.groups())
        return _safe_date(year, month, day)

    long_form = re.search(r"(\d{1,2})\.?\s*([a-zæøå]+)\.?\s+(\d{4})", text)
    if long_form:
        month = DANISH_MONTHS.get(long_form.group(2)[:3])
        if month:
            return _safe_date(int(long_form.group(3)), month, int(long_form.group(1)))

    return None


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None
