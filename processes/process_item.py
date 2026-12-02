"""Module to handle item processing"""

import ctypes
import json
import logging
import time

import uiautomation as auto
from mbu_dev_shared_components.solteqtand.application import SolteqTandApp
from mbu_dev_shared_components.solteqtand.application.exceptions import (
    ManualProcessingRequiredError,
    NotMatchingError,
    PatientNotFoundError,
)
from mbu_rpa_core.exceptions import BusinessError

from helpers import config
from helpers.ui_diagnostics import capture_ui_state
from processes.application_handler import get_app, reset
from processes.subprocesses.call_database import insert_manual_list
from processes.subprocesses.check_patient import (
    NoAppointmentFoundError,
    ORAppointmentFoundError,
    check_patient,
)
from processes.subprocesses.get_appointments import get_start_end_dates

logger = logging.getLogger(__name__)


def process_item(item_data: dict, item_reference: str):
    """Docstring"""
    sql_info = get_sql_info(item_data, item_reference)
    solteq_app = get_app()
    # This try-except catches all errors, and adds patient to manual list
    try:
        handle_patient(item_data, item_reference, solteq_app)
    except Exception as e:
        description = (
            str(e)
            if isinstance(e, BusinessError)
            else "Ukendt processeringsfejl. Tjek status på aftalen."
        )
        sql_info["description_var"] = description
        # Connects to RPA sql
        logger.info("Tilføjer person til manuel liste")

        start_date, _ = get_start_end_dates()

        insert_manual_list(
            sql_info=sql_info,
            date=start_date,
        )

        if app_is_clean():
            logger.info("Solteq Tand står på hovedvinduet, nulstilling springes over")
        else:
            reset()

        raise BusinessError(
            "Person tilføjet til manuel liste"
        ) from e  # Raises BusinessError in maun file to handle workitem status


def handle_patient(item_data: dict, item_reference: str, solteq_app: SolteqTandApp):
    """
    Function to process items in Ikke meddelte aftaler.
    Process changes status of appointments and sends out messages to patient.
    If any business error, queue element is added to a manual list in an SQL database.
    """

    # Find the patient
    SSN = item_data["Cpr"].replace("-", "")
    logger.info("Indtaster CPR og laver opslag")
    try:
        solteq_app.open_patient(SSN)
        # solteq_app.open_tab("Stamkort")
        logger.info("Patientjournalen blev åbnet")
    except TimeoutError as e:
        missing_contact_info = solteq_app.find_element_by_property(
            control=solteq_app.app_window, name="Manglende kontaktoplysninger"
        )
        if missing_contact_info:
            raise BusinessError("Intet telefonnummer knyttet til patienten.") from e
        else:
            raise e from e
    except (NotMatchingError, PatientNotFoundError, Exception) as e:
        logger.error(str(e))
        raise BusinessError("Fejl ved åbning af patient") from e

    patient_window = solteq_app.app_window

    # Here to check that patient fulfills criteria.
    # If OR aftale meddelt: close and put on manual
    try:
        appointment_control = check_patient(
            solteq_app=solteq_app,
            SSN=SSN,
        )
        solteq_app.change_appointment_status(
            appointment_control=appointment_control,
            set_status="OR Aftale meddelt",
            send_msg=True,
        )
    except (
        NotMatchingError,
        ORAppointmentFoundError,
        NoAppointmentFoundError,
        ManualProcessingRequiredError,
        Exception,
    ) as e:
        e_string = set_error_string(e)
        close_patient_window(solteq_app, patient_window)
        raise BusinessError(e_string) from e

    # Aftalen er behandlet: luk patientvinduet, så det ikke bliver stående
    # bag hovedvinduet til næste patient.
    if not close_patient_window(solteq_app, patient_window):
        reset()


def close_patient_window(solteq_app: SolteqTandApp, patient_window) -> bool:
    """Luk patientvinduet og vend tilbage til hovedvinduet.

    Der ventes på, at netop dette vindue (genkendt på vindueshåndtaget) lukker,
    ikke på at alle vinduer med AutomationId "FormPatient" er væk. Lukker
    vinduet ikke inden for ``config.PATIENT_CLOSE_TIMEOUT`` sekunder, gemmes
    screenshot og UI Automation-træ via ``capture_ui_state``, og fejlen logges
    uden at blive rejst.

    Args:
        solteq_app (SolteqTandApp): Solteq Tand-instansen. Dens ``app_window``
            sættes til hovedvinduet, når patientvinduet er lukket.
        patient_window: Patientvinduets control.

    Returns:
        bool: True hvis vinduet blev lukket og hovedvinduet fundet, ellers False.
    """
    logger.info("Lukker patientvindue")
    try:
        handle = patient_window.NativeWindowHandle
        patient_window.SetFocus()
        patient_window.GetWindowPattern().Close()

        deadline = time.monotonic() + config.PATIENT_CLOSE_TIMEOUT
        while _window_is_open(handle):
            if time.monotonic() > deadline:
                raise TimeoutError(
                    f"Patientvinduet lukkede ikke inden for {config.PATIENT_CLOSE_TIMEOUT} sekunder"
                )
            time.sleep(0.5)

        solteq_app.app_window = solteq_app.wait_for_control(
            auto.WindowControl, {"AutomationId": "FormFront"}, search_depth=2, timeout=5
        )
        solteq_app.app_window.SetFocus()
        return True
    except Exception as close_error:  # pylint: disable=broad-except
        logger.error(f"Patientvinduet kunne ikke lukkes: {close_error}")
        capture_ui_state("close_patient_window")
        return False


def _window_is_open(handle: int) -> bool:
    """Om vinduet med det givne håndtag stadig findes og er synligt."""
    user32 = ctypes.windll.user32
    return bool(user32.IsWindow(handle)) and bool(user32.IsWindowVisible(handle))


def app_is_clean() -> bool:
    """Om Solteq Tand står på hovedvinduet uden andre åbne vinduer.

    Kontrollerer at hovedvinduet (FormFront) findes, at Solteq Tand ikke har
    andre vinduer på topniveau, og at hovedvinduet ikke har underliggende
    vinduer som dialogbokse. Ved tvivl returneres False.
    """
    try:
        front = auto.WindowControl(searchDepth=2, AutomationId="FormFront")
        if not front.Exists(0, 0):
            logger.info("Hovedvinduet blev ikke fundet")
            return False
        pid = front.ProcessId
        other_windows = [
            f"{w.AutomationId or w.Name}"
            for w in auto.GetRootControl().GetChildren()
            if w.ProcessId == pid and w.AutomationId != "FormFront"
        ]
        child_windows = [
            f"{c.AutomationId or c.Name}"
            for c in front.GetChildren()
            if c.ControlTypeName == "WindowControl"
        ]
        if other_windows or child_windows:
            logger.info(
                f"Solteq Tand har andre åbne vinduer: {other_windows + child_windows}"
            )
            return False
        return True
    except Exception as e:  # pylint: disable=broad-except
        logger.info(f"Kunne ikke kontrollere Solteq Tands vinduer: {e}")
        return False


def set_error_string(error):
    if isinstance(error, NotMatchingError):
        e_string = "Indtastet CPR matcher ikke CPR fra den åbnede journal."
    elif isinstance(error, ORAppointmentFoundError):
        e_string = "'OR aftale meddelt' fundet"
    elif isinstance(error, NoAppointmentFoundError):
        e_string = "Ingen 'Ikke meddelt aftale' fundet"
    elif isinstance(error, ManualProcessingRequiredError):
        e_string = "Advarsel da aftale gemtes"
    else:
        e_string = "Ukendt fejl, tjek status på aftalen"

    return e_string


def get_sql_info(item_data: dict, item_reference: str):
    """Function to get SQL info for manual list from queue element"""
    item_data = json.loads(item_data) if not isinstance(item_data, dict) else item_data
    sql_info = {
        "name_var": item_data["Navn"],
        "cpr_var": item_data["Cpr"],
        "item_reference": item_reference,
        "appointment_type_var": item_data["Aftaletype"],
        "description_var": "",
    }
    return sql_info
