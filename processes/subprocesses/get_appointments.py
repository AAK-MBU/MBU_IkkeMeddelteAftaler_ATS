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

    set_date_in_picker(solteq_app, "DateTimePickerFromDate", start_date)
    set_date_in_picker(solteq_app, "DateTimePickerToDate", end_date)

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
    solteq_app: SolteqTandApp, automation_id: str, target: datetime
) -> None:
    """Indtast en dato i en datovælger i aftalebogens oversigt og verificér værdien.

    Datoen tastes som dag, måned og år adskilt af højrepil. Bagefter læses
    feltets værdi via UI Automation med gentagne forsøg, fordi Solteq Tand kan
    afvise UI Automation-kald kortvarigt mens aftalebogen opdateres.

    Args:
        solteq_app (SolteqTandApp): Solteq Tand-instansen med aftalebogen åben.
        automation_id (str): AutomationId på datovælgeren, fx "DateTimePickerFromDate".
        target (datetime): Datoen der skal indtastes.

    Raises:
        DateNotSetError: Hvis værdien ikke kan læses, eller hvis den læste dato
            ikke er den indtastede.
    """
    picker = solteq_app.wait_for_control(
        control_type=auto.PaneControl,
        search_params={"AutomationId": automation_id},
        search_depth=7,
    )
    picker.SendKeys(f"{target.day}{{right}}{target.month}{{right}}{target.year}")

    value = read_control_name(picker, automation_id)
    if value is None:
        raise DateNotSetError(
            f"Kunne ikke læse værdien af {automation_id} efter indtastning af "
            f"{target:%d-%m-%Y}."
        )

    actual = parse_danish_date(value)
    if actual is None:
        # Ukendt visningsformat: datoen kan ikke verificeres, men indtastningen er sket.
        logger.warning(
            f"Kunne ikke fortolke værdien '{value}' i {automation_id}. "
            f"Fortsætter uden verifikation af {target:%d-%m-%Y}."
        )
        return

    if actual != target.date():
        raise DateNotSetError(
            f"{automation_id} viser {actual:%d-%m-%Y}, men {target:%d-%m-%Y} blev indtastet."
        )

    logger.info(f"{automation_id} sat til {actual:%d-%m-%Y}")


def read_control_name(control: auto.Control, label: str) -> str | None:
    """Læs ``control.Name`` med gentagne forsøg ved UI Automation-fejl.

    Args:
        control (auto.Control): Elementet der skal læses.
        label (str): Navn på elementet til logning.

    Returns:
        str | None: Værdien, eller None hvis den ikke kunne læses inden for
            ``config.DATE_READ_ATTEMPTS`` forsøg.
    """
    for attempt in range(1, config.DATE_READ_ATTEMPTS + 1):
        time.sleep(config.DATE_READ_DELAY)
        try:
            return control.Name
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(
                f"Læsning af {label} fejlede (forsøg {attempt}/{config.DATE_READ_ATTEMPTS}): {e}"
            )
    return None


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
