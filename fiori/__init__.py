"""Playwright helpers for testing SAP Fiori / SAPUI5 applications."""

from .cases import (
    RoleCase,
    load_cases,
    normalised_search_name,
    search_candidates,
    title_and_subtitle,
)
from .config import CONFIG, FioriConfig
from .evidence import EvidenceBundle, NetworkRecorder, TimeWindow
from .launchpad import AppOpenAttempt, Launchpad
from .login import perform_login
from .result_csv import (
    AUTH_CODE_NONE,
    RESULT_COLUMNS,
    ResultRow,
    ResultWriter,
    auth_error_code,
)
from .sessions import launchpad_session, webgui_session
from .ui5 import current_hash, ui5_state, wait_for_hash_change, wait_for_ui5
from .webgui import WebGui, WebGuiError
from .whoami import AuthenticatedUser, WrongUserError, prime_session, require_user, whoami

__all__ = [
    "CONFIG",
    "FioriConfig",
    "Launchpad",
    "AppOpenAttempt",
    "RoleCase",
    "load_cases",
    "normalised_search_name",
    "search_candidates",
    "title_and_subtitle",
    "EvidenceBundle",
    "NetworkRecorder",
    "TimeWindow",
    "ResultRow",
    "ResultWriter",
    "RESULT_COLUMNS",
    "AUTH_CODE_NONE",
    "auth_error_code",
    "WebGui",
    "WebGuiError",
    "AuthenticatedUser",
    "WrongUserError",
    "whoami",
    "prime_session",
    "require_user",
    "launchpad_session",
    "webgui_session",
    "perform_login",
    "wait_for_ui5",
    "wait_for_hash_change",
    "current_hash",
    "ui5_state",
]
