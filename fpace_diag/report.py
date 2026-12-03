"""Readable output: terminal text, and a Markdown + JSON report you can hand to a garage."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from .diagnose import Diagnosis, describe_code
from .fix import FixResult

ICON = {"critical": "[!!]", "warning": "[! ]", "info": "[i ]"}


def diagnosis_text(d: Diagnosis) -> str:
    out = ["", "=" * 72, " JAGUAR F-PACE INFOTAINMENT DIAGNOSIS", "=" * 72]
    out.append(f" VIN:            {d.vin or 'not read'}")
    out.append(f" Model year:     {d.year or 'unknown'}   Infotainment: {d.system}")
    out.append(f" Battery:        {f'{d.voltage:.1f} V' if d.voltage is not None else 'unknown'}"
               f"{'   (engine running)' if d.rpm else ''}")
    out.append(f" Modules found:  {len(d.reports)}")
    out.append("")
    out.append(" MODULES AND CODES")
    for r in d.reports:
        status = "no codes" if not r.dtcs and not r.error else (r.error or f"{len(r.dtcs)} code(s)")
        out.append(f"   {r.module.label:<52} {status}")
        for dtc in r.dtcs:
            out.append(f"       {describe_code(dtc)}")
    out.append("")
    out.append(" FINDINGS")
    for f in d.findings:
        out.append(f" {ICON[f.severity]} {f.title}")
        out.append(_wrap(f.detail, "       "))
        for c in f.codes:
            out.append(f"       code: {c}")
        for a in f.actions:
            out.append(_wrap("-> " + a, "       ", "          "))
    out.append("")
    out.append(" WHAT TO DO, IN ORDER")
    for i, step in enumerate(d.plan, 1):
        out.append(_wrap(f"{i}. {step}", "   ", "      "))
    if d.reboot_target:
        tip = "recommended" if d.reboot_recommended else "available"
        out.append("")
        out.append(f" Diagnostic reboot {tip}: run the `fix` command (module {d.reboot_target.address}).")
    return "\n".join(out)


def fix_text(r: FixResult) -> str:
    out = ["", "-" * 72, " RESULT", "-" * 72, _wrap(r.verdict, " ")]
    if r.before:
        out.append(" Before:  " + ", ".join(d.full for d in r.before))
    if r.after is not None:
        out.append(" After:   " + (", ".join(d.full for d in r.after) or "none"))
    if r.next_steps:
        out.append(" Next:")
        for i, s in enumerate(r.next_steps, 1):
            out.append(_wrap(f"{i}. {s}", "   ", "      "))
    return "\n".join(out)


def save(d: Diagnosis | None, fix: FixResult | None, directory: str, screen_ok: bool | None = None) -> tuple[Path, Path]:
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    stamp, n = datetime.now().strftime("%Y%m%d-%H%M%S"), 1
    base = f"fpace-report-{stamp}"
    while (folder / f"{base}.md").exists():  # never overwrite an earlier report
        n += 1
        base = f"fpace-report-{stamp}-{n}"
    md, js = folder / f"{base}.md", folder / f"{base}.json"
    md.write_text(_markdown(d, fix, screen_ok))
    js.write_text(json.dumps(_data(d, fix, screen_ok), indent=2))
    return md, js


def _data(d: Diagnosis | None, fix: FixResult | None, screen_ok: bool | None) -> dict:
    data: dict = {"generated": datetime.now().isoformat(timespec="seconds")}
    if d:
        data.update(
            vin=d.vin, model_year=d.year, infotainment_system=d.system, battery_volts=d.voltage, engine_rpm=d.rpm,
            modules=[{"address": r.module.address, "identity": r.module.identity, "infotainment": r.module.infotainment,
                      "error": r.error, "dtcs": [{"code": x.full, "status": f"0x{x.status:02X}", "state": x.state,
                                                  "failure_type": x.ftb_text} for x in r.dtcs]} for r in d.reports],
            findings=[f.__dict__ for f in d.findings], plan=d.plan)
    if fix:
        data["fix"] = {"module": fix.module.address, "before": [x.full for x in fix.before or []],
                       "after": None if fix.after is None else [x.full for x in fix.after],
                       "came_back": fix.came_back, "boot_seconds": fix.boot_seconds, "verdict": fix.verdict,
                       "next_steps": fix.next_steps, "log": fix.log, "screen_working_after": screen_ok}
    return data


def _markdown(d: Diagnosis | None, fix: FixResult | None, screen_ok: bool | None) -> str:
    lines = ["# Jaguar F-Pace infotainment report", "", f"Generated {datetime.now():%d %b %Y %H:%M}", ""]
    if d:
        lines += ["| | |", "|---|---|", f"| VIN | {d.vin or 'not read'} |", f"| Model year | {d.year or 'unknown'} |",
                  f"| Infotainment | {d.system} |",
                  f"| Battery | {f'{d.voltage:.1f} V' if d.voltage is not None else 'unknown'} |", "",
                  "## Fault codes", "", "| Module | Code | Meaning | State |", "|---|---|---|---|"]
        for r in d.reports:
            if r.error:
                lines.append(f"| {r.module.label} | - | {r.error} | - |")
            for x in r.dtcs:
                lines.append(f"| {r.module.label} | {x.full} | {describe_code(x).split(': ', 1)[1]} | {x.state} |")
        lines += ["", "## Findings", ""]
        for f in d.findings:
            lines.append(f"- **{f.severity.upper()} - {f.title}.** {f.detail}")
            lines += [f"  - code `{c}`" for c in f.codes]
            lines += [f"  - {a}" for a in f.actions]
        lines += ["", "## Plan", ""] + [f"{i}. {s}" for i, s in enumerate(d.plan, 1)]
    if fix:
        lines += ["", "## Diagnostic reboot", "", fix.verdict, "",
                  f"- Before: {', '.join(x.full for x in fix.before or []) or 'none'}",
                  f"- After: {'not read' if fix.after is None else (', '.join(x.full for x in fix.after) or 'none')}"]
        if screen_ok is not None:
            lines.append(f"- Screen working afterwards: {'yes' if screen_ok else 'no'}")
        lines += ["", "### Next steps", ""] + [f"{i}. {s}" for i, s in enumerate(fix.next_steps, 1)]
        lines += ["", "### Log", "", "```", *fix.log, "```"]
    return "\n".join(lines) + "\n"


def _wrap(text: str, first: str, rest: str | None = None, width: int = 78) -> str:
    import textwrap

    return textwrap.fill(text, width, initial_indent=first, subsequent_indent=rest if rest is not None else first)
