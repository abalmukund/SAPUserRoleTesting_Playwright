"""Evidence capture.

Every run writes a self-contained folder per case:

    evidence/<run-id>/<case-id>/
        manifest.json          everything machine-readable, incl. timestamps
        01-launchpad.png       what the test user saw
        02-after-tile.png
        03-su53.png            the authorization diagnostic
        03-su53.txt            its screen text, for grepping
        04-gateway-log.png
        04-gateway-log.txt
        network-failures.json  4xx/5xx responses, with the OData URLs

The manifest is the artifact to attach to a ticket -- it names the user, the
app, the measured time window, and the verdict, so the screenshots are not
floating free of their context.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page

# Only these are worth recording as authorization evidence.
AUTH_FAILURE_STATUSES = (401, 403)


@dataclass
class TimeWindow:
    """Wall-clock window around the step whose authorization checks we want."""

    started_at: datetime
    ended_at: datetime | None = None
    # Earliest instant that could possibly belong to this case -- normally when
    # its own session was opened. See `padded` for why this is not optional in
    # practice.
    not_before: datetime | None = None

    def close(self) -> "TimeWindow":
        self.ended_at = datetime.now().astimezone()
        return self

    def padded(self, minutes: int, offset_minutes: int = 0) -> tuple[datetime, datetime]:
        """The window widened by `minutes` and shifted into system time.

        `offset_minutes` converts local wall clock to the SAP system's clock,
        which is what SU53 and the Gateway log report in.

        The backward pad is **clamped to `not_before`**, and without that clamp
        a whole matrix cross-contaminates. The pad exists to absorb clock skew,
        but at its default of 10 minutes it reaches back further than a row
        takes to run: in a 10-row run every row's window covered the entire run,
        so each row inherited every earlier row's denials. The giveaway was
        monotonically rising counts -- 8, 10, 12, 14 ... 20 -- which is a
        shape no real set of findings has.

        A case's own authorization checks cannot predate its own logon, so that
        is the floor. The forward pad needs no clamp: SU53 is read before the
        next case starts.
        """
        if self.ended_at is None:
            raise RuntimeError("TimeWindow is still open -- call close() first.")
        shift = timedelta(minutes=offset_minutes)
        pad = timedelta(minutes=minutes)

        start = self.started_at + shift - pad
        if self.not_before is not None:
            start = max(start, self.not_before + shift)

        return (start, self.ended_at + shift + pad)

    def to_dict(self) -> dict[str, Any]:
        return {
            "started_at": self.started_at.isoformat(timespec="seconds"),
            "ended_at": self.ended_at.isoformat(timespec="seconds") if self.ended_at else None,
            "not_before": (
                self.not_before.isoformat(timespec="seconds") if self.not_before else None
            ),
            "duration_seconds": (
                round((self.ended_at - self.started_at).total_seconds(), 1)
                if self.ended_at
                else None
            ),
        }


@dataclass
class NetworkRecorder:
    """Collects HTTP failures, console errors, and uncaught page errors.

    A 403 on an OData service is often the clearest single piece of evidence
    that an authorization check failed, and it is free to collect.
    """

    page: Page
    failed_responses: list[dict[str, Any]] = field(default_factory=list)
    console_errors: list[str] = field(default_factory=list)
    page_errors: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.page.on("response", self._on_response)
        self.page.on("console", self._on_console)
        self.page.on("pageerror", self._on_page_error)

    def _on_response(self, response) -> None:
        try:
            status = response.status
            if status < 400:
                return
            self.failed_responses.append(
                {
                    "status": status,
                    "url": response.url,
                    "method": response.request.method,
                    "resource_type": response.request.resource_type,
                    "at": datetime.now().astimezone().isoformat(timespec="seconds"),
                }
            )
        except PlaywrightError:
            # Response object can go away if the page navigated. Not worth failing over.
            pass

    def _on_console(self, message) -> None:
        if message.type == "error":
            self.console_errors.append(message.text)

    def _on_page_error(self, error) -> None:
        self.page_errors.append(str(error))

    @property
    def auth_failures(self) -> list[dict[str, Any]]:
        return [r for r in self.failed_responses if r["status"] in AUTH_FAILURE_STATUSES]

    @property
    def odata_auth_failures(self) -> list[dict[str, Any]]:
        return [r for r in self.auth_failures if "/sap/opu/odata" in r["url"].lower()]

    def reset(self) -> None:
        self.failed_responses.clear()
        self.console_errors.clear()
        self.page_errors.clear()

    def to_dict(self) -> dict[str, Any]:
        return {
            "failed_responses": self.failed_responses,
            "auth_failures": self.auth_failures,
            "console_errors": self.console_errors[:50],
            "page_errors": self.page_errors[:50],
        }

    def detach(self) -> None:
        try:
            self.page.remove_listener("response", self._on_response)
            self.page.remove_listener("console", self._on_console)
            self.page.remove_listener("pageerror", self._on_page_error)
        except (PlaywrightError, KeyError):
            pass


class EvidenceBundle:
    """One folder of evidence for one case."""

    def __init__(self, root: Path, run_id: str, case_id: str):
        self.dir = root / run_id / case_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id
        self.case_id = case_id
        self.manifest: dict[str, Any] = {
            "run_id": run_id,
            "case_id": case_id,
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "steps": [],
            "files": [],
        }

    # ------------------------------------------------------------------ writes

    def screenshot(self, page: Page, name: str, full_page: bool = True) -> Path | None:
        target = self.dir / f"{name}.png"
        try:
            page.screenshot(path=str(target), full_page=full_page)
        except PlaywrightError as exc:
            self.step(f"screenshot {name} failed", detail=str(exc))
            return None
        self.manifest["files"].append(target.name)
        return target

    def save_text(self, name: str, text: str) -> Path:
        target = self.dir / f"{name}.txt"
        target.write_text(text or "", encoding="utf-8")
        self.manifest["files"].append(target.name)
        return target

    def save_json(self, name: str, payload: Any) -> Path:
        target = self.dir / f"{name}.json"
        target.write_text(
            json.dumps(payload, indent=2, default=str, ensure_ascii=False), encoding="utf-8"
        )
        self.manifest["files"].append(target.name)
        return target

    def save_html(self, page: Page, name: str) -> Path | None:
        target = self.dir / f"{name}.html"
        try:
            target.write_text(page.content(), encoding="utf-8")
        except PlaywrightError:
            return None
        self.manifest["files"].append(target.name)
        return target

    # --------------------------------------------------------------- recording

    def step(self, description: str, **detail: Any) -> None:
        """Append a timestamped line to the run log. Also printed, so a failing
        test's output reads as a narrative of how far it got."""
        entry = {
            "at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "step": description,
            **detail,
        }
        self.manifest["steps"].append(entry)
        extra = " ".join(f"{k}={v!r}" for k, v in detail.items())
        print(f"[evidence] {description}" + (f" ({extra})" if extra else ""))

    def record(self, key: str, value: Any) -> None:
        if hasattr(value, "to_dict"):
            value = value.to_dict()
        elif hasattr(value, "__dataclass_fields__"):
            value = asdict(value)
        self.manifest[key] = value

    def write_manifest(self) -> Path:
        target = self.dir / "manifest.json"
        target.write_text(
            json.dumps(self.manifest, indent=2, default=str, ensure_ascii=False),
            encoding="utf-8",
        )
        return target
