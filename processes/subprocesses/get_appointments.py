"""Module for functions related to retrieving appointments for the queue"""

import calendar
import json
import logging
import re
import time
from collections import deque
from dataclasses import dataclass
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

    set_date_window(solteq_app, start_date.date(), end_date.date())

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


FROM_PICKER = "DateTimePickerFromDate"
TO_PICKER = "DateTimePickerToDate"

# Felterne i datovælgeren i den rækkefølge, de står i: dag, måned, år.
DATE_FIELDS = ("day", "month", "year")
FIELD_NAMES = {"day": "dag", "month": "måned", "year": "år"}

DateWindow = tuple[date, date]


@dataclass(frozen=True)
class DateEdit:
    """Indtastning af ét felt i én af aftalebogens datovælgere.

    Attributes:
        picker (str): FROM_PICKER eller TO_PICKER.
        field (str): "day", "month" eller "year".
        value (int): Værdien der tastes i feltet.
    """

    picker: str
    field: str
    value: int

    def __str__(self) -> str:
        side = "fra-dato" if self.picker == FROM_PICKER else "til-dato"
        return f"{side} {FIELD_NAMES[self.field]} = {self.value}"


def set_date_window(solteq_app: SolteqTandApp, start: date, end: date) -> None:
    """Sæt aftalebogens fra- og til-dato uden at åbne et stort datovindue undervejs.

    Solteq Tand genindlæser aftalebogen, hver gang et felt (dag, måned eller år)
    i en datovælger ændres, og et vindue på fx et år tager så lang tid at
    indlæse, at programmet fryser. Når fra-datoen kommer efter til-datoen,
    flytter Solteq Tand selv til-datoen med, så hele datoer kan ikke tastes
    i en fast rækkefølge uden risiko for et stort mellemvindue.

    Datoerne sættes derfor ét felt ad gangen. Før hvert felt læses begge
    datovælgere, og ``plan_next_edit`` vælger et felt, hvor det forventede
    vindue enten er omvendt (fra efter til, hvilket ikke giver aftaler) eller
    højst ``config.MAX_DATE_WINDOW_DAYS`` dage langt.

    Args:
        solteq_app (SolteqTandApp): Solteq Tand-instansen med aftalebogens oversigt åben.
        start (date): Ønsket fra-dato.
        end (date): Ønsket til-dato.

    Raises:
        DateNotSetError: Hvis datoerne ikke kan læses, ikke kan sættes uden et
            stort mellemvindue, eller ikke er sat efter ``config.MAX_DATE_EDITS``
            indtastninger.
    """
    pickers = {
        automation_id: solteq_app.wait_for_control(
            control_type=auto.PaneControl,
            search_params={"AutomationId": automation_id},
            search_depth=7,
        )
        for automation_id in (FROM_PICKER, TO_PICKER)
    }
    target = (start, end)
    allow_to_inversion = True

    current = wait_for_window(pickers)
    logger.info(
        f"Aftalebogen viser {_fmt_window(current)}, skal vise {_fmt_window(target)}"
    )

    for _ in range(config.MAX_DATE_EDITS):
        if current == target:
            logger.info(f"Aftalebogen viser {_fmt_window(current)}")
            return

        edit = plan_next_edit(
            current, target, config.MAX_DATE_WINDOW_DAYS, allow_to_inversion
        )
        if edit is None:
            raise DateNotSetError(
                f"Kan ikke komme fra {_fmt_window(current)} til {_fmt_window(target)} "
                f"uden et datovindue på over {config.MAX_DATE_WINDOW_DAYS} dage."
            )

        expected = apply_edit(current, edit)
        logger.info(f"Taster {edit}, forventer {_fmt_window(expected)}")
        type_field(pickers[edit.picker], edit)

        current = wait_for_window(pickers, edit.picker, expected)
        if current != expected:
            logger.info(f"Solteq Tand justerede datoerne til {_fmt_window(current)}")
            if (
                edit.picker == TO_PICKER
                and current[1] != expected[1]
                and expected[0] > expected[1]
            ):
                # Solteq Tand tillader ikke en til-dato før fra-datoen.
                allow_to_inversion = False
        if not is_safe(current, config.MAX_DATE_WINDOW_DAYS):
            logger.warning(
                f"Aftalebogen viser et stort datovindue: {_fmt_window(current)}"
            )

    raise DateNotSetError(
        f"Aftalebogen viser {_fmt_window(current)} efter {config.MAX_DATE_EDITS} "
        f"indtastninger, men skulle vise {_fmt_window(target)}."
    )


def plan_next_edit(
    current: DateWindow,
    target: DateWindow,
    max_window_days: int,
    allow_to_inversion: bool = True,
) -> DateEdit | None:
    """Find den første indtastning på den korteste sikre vej til målvinduet.

    Søger bredt over indtastninger af ét felt til målets værdi. En vej er
    sikker, når hvert mellemvindue er omvendt eller højst ``max_window_days``
    dage langt (se ``is_safe``). Indtastningernes virkning forudsiges med
    ``apply_edit``.

    Args:
        current (DateWindow): Nuværende (fra, til).
        target (DateWindow): Ønsket (fra, til).
        max_window_days (int): Største tilladte antal dage mellem fra og til.
        allow_to_inversion (bool): Om en til-dato må tastes før fra-datoen.
            Er det ikke tilladt, kan Solteq Tand ikke forventes at lade det
            omvendte vindue stå.

    Returns:
        DateEdit | None: Næste indtastning, eller None hvis der ikke findes en
        sikker vej, eller ``current`` allerede er målet.
    """
    first_edit: dict[DateWindow, DateEdit | None] = {current: None}
    queue = deque([current])

    while queue:
        state = queue.popleft()
        if state == target:
            return first_edit[state]
        for picker, target_date in ((FROM_PICKER, target[0]), (TO_PICKER, target[1])):
            for field in DATE_FIELDS:
                edit = DateEdit(picker, field, getattr(target_date, field))
                new_state = apply_edit(state, edit)
                if new_state in first_edit or not is_safe(new_state, max_window_days):
                    continue
                if (
                    not allow_to_inversion
                    and picker == TO_PICKER
                    and new_state[0] > new_state[1]
                ):
                    continue
                first_edit[new_state] = first_edit[state] or edit
                queue.append(new_state)

    return None


def apply_edit(window: DateWindow, edit: DateEdit) -> DateWindow:
    """Forudsig datoerne efter en indtastning.

    Datovælgeren holder dagen inden for månedens længde. Kommer fra-datoen
    efter til-datoen, flytter Solteq Tand til-datoen til fra-datoen. Kommer
    til-datoen før fra-datoen, antages begge at blive stående.

    Args:
        window (DateWindow): (fra, til) før indtastningen.
        edit (DateEdit): Indtastningen.

    Returns:
        DateWindow: Forventet (fra, til) efter indtastningen.
    """
    from_date, to_date = window
    if edit.picker == FROM_PICKER:
        from_date = _with_field(from_date, edit.field, edit.value)
        to_date = max(to_date, from_date)
    else:
        to_date = _with_field(to_date, edit.field, edit.value)
    return from_date, to_date


def is_safe(window: DateWindow, max_window_days: int) -> bool:
    """Afgør om et datovindue er hurtigt at indlæse.

    Et omvendt vindue (fra efter til) giver ingen aftaler og er derfor sikkert.
    """
    from_date, to_date = window
    return from_date > to_date or (to_date - from_date).days <= max_window_days


def _with_field(value: date, field: str, new: int) -> date:
    parts = {"year": value.year, "month": value.month, "day": value.day, field: new}
    last_day = calendar.monthrange(parts["year"], parts["month"])[1]
    return date(parts["year"], parts["month"], min(parts["day"], last_day))


def type_field(picker: auto.Control, edit: DateEdit) -> None:
    """Tast ét felt i en datovælger.

    Datovælgeren antages at have dagfeltet valgt, når den får fokus. Der
    flyttes med højrepil hen til feltet, værdien tastes, og der flyttes
    tilbage til dagfeltet, hvilket også gemmer værdien. Dagfeltet gemmes ved
    at flytte frem og tilbage. Dermed er dagfeltet valgt igen bagefter.
    """
    steps = DATE_FIELDS.index(edit.field)
    if steps == 0:
        keys = f"{edit.value}{{right}}{{left}}"
    else:
        keys = "{right}" * steps + str(edit.value) + "{left}" * steps
    picker.SendKeys(keys)


def wait_for_window(
    pickers: dict[str, auto.Control],
    edited: str | None = None,
    expected: DateWindow | None = None,
) -> DateWindow:
    """Vent til begge datovælgere kan læses og har fundet ro, og returnér (fra, til).

    Mens Solteq Tand genindlæser aftalebogen, afvises UI Automation-kald
    (COMError), eller felterne viser en mellemliggende dato. Ventetiden slutter,
    når den redigerede datovælger viser den forventede dato, eller når begge
    datovælgere har vist de samme datoer ``config.DATE_SETTLE_READS`` gange i træk.
    Den forventede dato skal ses to gange i træk, så en justering af den anden
    datovælger også når at slå igennem.

    Args:
        pickers (dict): Datovælgerne efter AutomationId.
        edited (str | None): AutomationId på den datovælger, der lige er tastet i.
        expected (DateWindow | None): Forventet (fra, til) efter indtastningen.

    Returns:
        DateWindow: De datoer, datovælgerne viser.

    Raises:
        DateNotSetError: Hvis en dato ikke kan fortolkes, eller datovælgerne
            ikke finder ro inden for ``config.DATE_SET_TIMEOUT`` sekunder.
    """
    started = time.monotonic()
    deadline = started + config.DATE_SET_TIMEOUT
    read_errors = 0
    last_window = None
    stable_reads = 0

    while time.monotonic() < deadline:
        time.sleep(config.DATE_READ_DELAY)
        try:
            values = {key: picker.Name for key, picker in pickers.items()}
        except Exception as e:  # pylint: disable=broad-except
            read_errors += 1
            if read_errors == 1:
                logger.info(
                    "Datovælgerne kan ikke læses endnu, Solteq Tand opdaterer "
                    f"sandsynligvis aftalebogen ({e}). Venter."
                )
            stable_reads = 0
            continue

        if not all(value.strip() for value in values.values()):
            # Tom værdi ses mens feltet opdateres.
            stable_reads = 0
            continue

        parsed = {key: parse_danish_date(value) for key, value in values.items()}
        for key, value in parsed.items():
            if value is None:
                raise DateNotSetError(
                    f"Kunne ikke fortolke værdien '{values[key]}' i {key}."
                )
        window = (parsed[FROM_PICKER], parsed[TO_PICKER])

        stable_reads = stable_reads + 1 if window == last_window else 1
        last_window = window

        if expected is not None and edited is not None and stable_reads > 1:
            index = 0 if edited == FROM_PICKER else 1
            if window[index] == expected[index]:
                return window
        if stable_reads >= config.DATE_SETTLE_READS:
            return window

    shown = f"viser {_fmt_window(last_window)}" if last_window else "kunne ikke læses"
    raise DateNotSetError(
        f"Datovælgerne {shown} efter {config.DATE_SET_TIMEOUT} sekunder "
        f"({read_errors} mislykkede læsninger)."
    )


def _fmt_window(window: DateWindow) -> str:
    return f"{window[0]:%d-%m-%Y} til {window[1]:%d-%m-%Y}"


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
