"""Run an existing APSAM tensile AMOP project from VS Code. See APSAM_AMOP_GUIDE.md."""

import argparse
import csv
import json
import math
import re
import statistics
import time
from pathlib import Path
from tempfile import mkdtemp


# The live Workbench project uses Pa and m. The prompts and CSVs use engineering units.
E, T, S, U = "youngs_modulus_GPa", "thickness_mm", "max_stress_MPa", "max_deformation_mm"
SI_PER_UNIT = {E: 1e9, T: 1e-3, S: 1e6, U: 1e-3}
LABELS = {E: "Young's modulus (GPa)", T: "thickness (mm)",
          S: "maximum equivalent stress (MPa)", U: "maximum total deformation (mm)"}
ALIASES = {E: ("youngsmodulus", "youngmodulus", "e"), T: ("thickness", "specimenthickness"),
           S: ("equivalentstressmaximum", "maxequivalentstress", "maxstress", "stress"),
           U: ("totaldeformationmaximum", "maxtotaldeformation", "maxdeformation", "deformation")}
OUTPUT_ROOT = Path.home() / "TensileResults"
FIELDS = ["source", "state_id", "design_id", "design_status", E, T, S, U,
          "min_stress_MPa", "stress_limit_MPa", "min_deformation_mm", "deformation_limit_mm",
          "native_feasible", "decision", "run_status"]
TERMINAL = {"IDLE", "FINISHED", "STOPPED", "ABORTED", "FAILED", "ERROR"}


def pick_file(title, pattern):
    from tkinter import Tk, filedialog

    window = Tk()
    window.withdraw()
    try:
        selected = filedialog.askopenfilename(parent=window, title=title, filetypes=[pattern])
        return Path(selected).resolve() if selected else None
    finally:
        window.destroy()


def result_folder(prefix):
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    folder = Path(mkdtemp(prefix=prefix, dir=OUTPUT_ROOT))
    print("Results folder:", folder, flush=True)
    return folder


def select_name(key, names):
    # OSL can add a Workbench P-number or keep the apostrophe in Young's_Modulus.
    def normalized(name):
        name = re.sub(r"^p\d+[\W_]+|[\W_]+p\d+$", "", name.casefold())
        return "".join(c for c in name if c.isalnum())

    matches = [name for name in names if normalized(name) in ALIASES[key]]
    if len(matches) == 1:
        return matches[0]
    if not names:
        raise ValueError(f"No available field for {LABELS[key]}. Check the AMOP registration.")
    print(f"Choose the field for {LABELS[key]}:")
    for i, name in enumerate(names, 1):
        print(f"  {i}. {name}")
    while True:
        answer = input("Number: ").strip()
        if answer.isdecimal() and 1 <= int(answer) <= len(names):
            return names[int(answer) - 1]


def find_amop(root):
    from ansys.optislang.core.nodes import ExecutionOption, System

    found = []

    def visit(system, inside_amop=False):
        for node in system.get_nodes():
            if not node.get_execution_options() & ExecutionOption.ACTIVE:
                continue
            kind = node.type.id
            if kind in {"EA", "Sensitivity"}:
                raise ValueError(f"Also active: {node.get_name()} ({kind}). Open the single-AMOP "
                                 "version of the project, or deactivate that extra study in a copy.")
            if kind == "AMOP":
                found.append(node)
            if inside_amop and kind in {"Mopsolver", "PMopsolver", "fmopsolver"}:
                raise ValueError("This AMOP evaluates a saved metamodel. Select the AMOP with "
                                 "your tensile Workbench model so the CSV contains FE evaluations.")
            if isinstance(node, System):
                visit(node, inside_amop or kind == "AMOP")

    visit(root)
    if len(found) != 1:
        raise ValueError(f"Found {len(found)} active AMOP systems. Select the .opf for your "
                         "single tensile AMOP study. The AMOP display name can be anything.")
    return found[0]


def ask_bounds(key, default):
    is_input = key in (E, T)
    low, high = default
    shown = f"{low:g} {high:g}" if low is not None else f"{high:g}"
    hint = "min max" if is_input else "maximum, or minimum maximum"
    while True:
        text = input(f"{LABELS[key]}, {hint} [{shown}]: ").strip()
        try:
            values = [float(n) for n in text.split()] if text else list(default)
            if not is_input and len(values) == 1:
                values.insert(0, None)
            low, high = values
            if not math.isfinite(high) or high <= 0:
                raise ValueError
            if low is not None and (not math.isfinite(low) or not 0 <= low <= high):
                raise ValueError
            if is_input and (low is None or low <= 0 or (key == T and low == high)):
                raise ValueError
            return low, high
        except ValueError:
            pass
        if is_input:
            print("Enter positive minimum and maximum values, separated by a space. "
                  "Only Young's modulus can use equal bounds.")
        else:
            print("Enter a positive maximum, or a nonnegative minimum followed by a positive maximum.")


def configure(amop):
    """Read the real system, then change only the requested fields in the run copy."""
    from ansys.optislang.core.project_parametric import (
        ComparisonType, ConstraintCriterion, ParameterResolution,
    )

    params = {p.name: p for p in amop.parameter_manager.get_parameters()}
    outputs = list(amop.response_manager.get_responses_names())
    names = {E: select_name(E, list(params)), S: select_name(S, outputs)}
    names[T] = select_name(T, [n for n in params if n != names[E]])
    names[U] = select_name(U, [n for n in outputs if n != names[S]])
    print("Detected SI fields:", {k: names[k] for k in (E, T, S, U)})

    # Read the native container so a change of range preserves units, IDs and linking metadata.
    manager = amop.get_property("ParameterManager")
    raw = {p["name"]: p for p in manager["parameter_container"]}
    criteria = amop.criteria_manager
    saved = criteria.get_criteria()
    minimum, upper, lower = ComparisonType.MIN, ComparisonType.LESSEQUAL, ComparisonType.GREATEREQUAL
    objectives = [c for c in saved if c.criterion in (minimum, ComparisonType.MAX)]
    if len(objectives) != 1 or (objectives[0].expression.strip(), objectives[0].criterion) != (names[T], minimum):
        raise ValueError("In AMOP > Criteria, set the single objective to the thickness input, MIN.")
    bounds = {}
    changed = False
    for key in (E, T):
        p = raw[names[key]]
        prop = p.get("deterministic_property", {})
        resolution = getattr(params[names[key]], "deterministic_resolution", None)
        if not prop or resolution != ParameterResolution.CONTINUOUS:
            raise ValueError(f"Use a continuous input for {p['name']} in AMOP > Parameter.")
        scale = SI_PER_UNIT[key]
        ref = float(p["reference_value"])
        default = (prop["lower_bound"] / scale, prop["upper_bound"] / scale)
        if p.get("const") and key == E:
            default = (ref / scale, ref / scale)
        low, high = bounds[key] = ask_bounds(key, default)
        fixed = low == high
        if (low, high) == default and bool(p.get("const")) == fixed:
            continue
        a, b = low * scale, high * scale
        # A fixed E can retain a nonzero-width domain with its reference fixed at E.
        if fixed:
            a, b = min(a, prop["lower_bound"]), max(b, prop["upper_bound"])
        prop.update(lower_bound=a, upper_bound=b)
        p["const"] = fixed
        if fixed or not a <= ref <= b:
            p["reference_value"] = low * scale if fixed else (a + b) / 2
        changed = True
    for p in raw.values():
        if p["name"] not in (names[E], names[T]) and "deterministic_property" in p:
            if not p.get("const"):
                p["const"] = True
                changed = True
            print(f"Fixed input: {p['name']} = {p['reference_value']} (project units)")
    if changed:
        amop.set_property("ParameterManager", manager)

    recognized = {objectives[0].name}
    for key in (S, U):
        rows = {}
        for c in saved:
            if isinstance(c, ConstraintCriterion) and c.expression.strip() == names[key] and c.criterion in (lower, upper):
                if c.criterion in rows:
                    raise ValueError(f"Duplicate limit on {names[key]}. Check the AMOP Criteria tab.")
                rows[c.criterion] = c
                recognized.add(c.name)
        if upper not in rows:
            raise ValueError(f"Add an upper (<=) constraint for {names[key]} in AMOP > Criteria.")
        scale = SI_PER_UNIT[key]
        try:
            saved_low = float(rows[lower].limit_expression) / scale if lower in rows else None
            saved_high = float(rows[upper].limit_expression) / scale
        except ValueError as exc:
            raise ValueError(f"Use numeric limits for {names[key]} as in the APSAM example.") from exc
        limits = bounds[key] = ask_bounds(key, (saved_low, saved_high))
        for op, value, old in zip((lower, upper), limits, (saved_low, saved_high)):
            if value == old:
                continue
            if value is None:
                criteria.remove_criterion(rows[op].name)
            elif op in rows:
                criteria.modify_criterion_property(rows[op].name, "limit_expression", repr(value * scale))
            else:
                name = "apsam_min_" + ("stress" if key == S else "deformation")
                if any(c.name == name for c in saved):
                    raise ValueError(f"Criterion name {name} is already in use.")
                criteria.add_criterion(ConstraintCriterion(name=name, expression=names[key],
                                       criterion=op, limit_expression=repr(value * scale)))
    additional_checks = any(isinstance(c, ConstraintCriterion) and c.name not in recognized for c in saved)
    return names, bounds, additional_checks


def scalar(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def decision(row, bounds, additional_checks=False):
    if row["design_status"] != "SUCCEEDED":
        return row["design_status"]
    if any(row[k] is None for k in (E, T, S, U)):
        return "MISSING_VALUE"
    for key in (E, T):
        lo, hi = bounds[key]
        value = row[key]
        if ((value < lo and not math.isclose(value, lo, rel_tol=1e-12))
                or (value > hi and not math.isclose(value, hi, rel_tol=1e-12))):
            return "OUTSIDE_INPUT_RANGE"
    if row[S] < 0 or row[U] < 0:
        return "INVALID_MAXIMUM"
    failed = []
    for key, label in ((S, "STRESS"), (U, "DEFORMATION")):
        lo, hi = bounds[key]
        if ((row[key] > hi and not math.isclose(row[key], hi, rel_tol=1e-14))
                or (lo is not None and row[key] < lo and not math.isclose(row[key], lo, rel_tol=1e-14))):
            failed.append(label)
    if failed:
        return "FAIL_" + "_AND_".join(failed)
    if row["native_feasible"] is False:
        return "NATIVE_INFEASIBLE"
    if additional_checks and row["native_feasible"] is not True:
        return "FEASIBILITY_UNKNOWN"
    return "PASS"


def collect(amop, records, names, bounds, additional_checks, final):
    for state in amop.get_states_ids():
        # A newly started state can exist before optiSLang allocates its design table.
        try:
            dm = amop.design_manager
            states = dm.get_designs(state, include_design_values=False)
            if not states:
                continue
        except (KeyError, TypeError):
            if final:
                raise
            continue
        try:
            values = {d.id: d for d in dm.get_designs(state)}
        except (KeyError, TypeError):
            values = {}
        for state_design in states:
            design = values.get(state_design.id, state_design)
            if state_design.id not in values and state_design.status.name == "SUCCEEDED":
                if final:
                    design = dm.get_design(state_design.id)
                elif (state, state_design.id) in records:
                    continue
            inputs = {v.name: v.value for v in design.parameters}
            outputs = {v.name: v.value for v in design.responses}
            row = dict(source="AMOP", state_id=state, design_id=design.id,
                       design_status=design.status.name, native_feasible=design.feasibility)
            for key, source in ((E, inputs), (T, inputs), (S, outputs), (U, outputs)):
                value = scalar(source.get(names[key]))
                row[key] = value / SI_PER_UNIT[key] if value is not None else None
            if names[E] not in inputs and bounds[E][0] == bounds[E][1]:
                row[E] = bounds[E][0]
            row["decision"] = decision(row, bounds, additional_checks)
            records[(state, design.id)] = row


def write_csv(path, rows, fields):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    try:
        tmp.replace(path)
    except PermissionError:
        if not path.exists():
            raise
        # A spreadsheet opened in Excel can lock the target on Windows.
        alternate = path.with_stem(path.stem + "_latest")
        tmp.replace(alternate)
        print("Close the open CSV to resume normal updates. Latest snapshot:", alternate, flush=True)
        return alternate
    return path


def ranks(values):
    """Average the ranks of tied values for a Spearman correlation."""
    result = {}
    ordered = sorted(values)
    first = 0
    while first < len(ordered):
        end = first + 1
        while end < len(ordered) and ordered[end] == ordered[first]:
            end += 1
        result[ordered[first]] = (first + 1 + end) / 2
        first = end
    return [result[v] for v in values]


def export(folder, records, status, bounds):
    limits = dict(min_stress_MPa=bounds[S][0], stress_limit_MPa=bounds[S][1],
                  min_deformation_mm=bounds[U][0], deformation_limit_mm=bounds[U][1])
    rows = [dict(row, run_status=status, **limits) for row in records.values()]
    all_path = write_csv(folder / "amop_designs.csv", rows, FIELDS)
    passing = [r for r in rows if r["decision"] == "PASS"]
    thinnest = min((r[T] for r in passing), default=None)
    best = [r for r in passing if r[T] == thinnest]
    best_path = write_csv(folder / "best_design.csv", best, FIELDS)
    return best, all_path, best_path


def sensitivity_csv(folder, records):
    # Include infeasible, successfully solved cases in the sensitivity summary, too.
    valid = [r for r in records.values() if r["design_status"] == "SUCCEEDED"
             and r["decision"] not in {"MISSING_VALUE", "INVALID_MAXIMUM", "OUTSIDE_INPUT_RANGE"}]
    rows = []
    for key in (E, T):
        for response in (S, U):
            x = [r[key] for r in valid]
            y = [r[response] for r in valid]
            rho = ""
            if len(x) >= 3 and len(set(x)) > 1 and len(set(y)) > 1:
                rho = statistics.correlation(ranks(x), ranks(y))
            rows.append(dict(input=key, response=response, samples=len(x), spearman_rho=rho))
    write_csv(folder / "sensitivity.csv", rows, ["input", "response", "samples", "spearman_rho"])


def run_project(template):
    try:
        from ansys.optislang.core import Optislang
        from ansys.optislang.core.utils import get_osl_exec
    except ModuleNotFoundError as exc:
        raise SystemExit("Install PyOptiSLang in the selected VS Code interpreter: "
                         "python -m pip install ansys-optislang-core==1.7.0") from exc
    if template.suffix.lower() != ".opf" or not template.is_file():
        raise ValueError("Choose the standalone AMOP .opf. In Workbench use optiSLang > Go To optiSLang.")
    launch = dict(project_path=template, no_run=True, force=False, ini_timeout=120)
    if get_osl_exec() is None:
        exe = pick_file("Locate the installed optislang.com or executable", ("Executable", "*"))
        if exe is None:
            return
        launch["executable"] = exe

    folder = result_folder("amop_")
    with Optislang(**launch) as osl:
        app = osl.application
        app.save_as(folder / "run.opf", force=False, reset=True)
        project = app.project
        amop = find_amop(project.root_system)
        print("Using AMOP:", amop.get_name(), "\nPress Enter to keep each saved value.")
        names, bounds, extra = configure(amop)
        settings = dict(template=str(template), amop=amop.get_name(), fields=names,
                        bounds=bounds, objective="MIN thickness", native_units="Pa and m")
        (folder / "settings.json").write_text(json.dumps(settings, indent=2), encoding="utf-8")
        app.save()
        records = {}
        run_status = "STARTING"
        export(folder, records, run_status, bounds)
        last_progress = None
        try:
            print("Starting the saved AMOP workflow. Workbench/Mechanical evaluates the designs.", flush=True)
            project.start(wait_for_started=True, wait_for_finished=False)
            while True:
                status = project.get_status()
                if not status:
                    raise RuntimeError("The optiSLang project is no longer available.")
                run_status = status.upper()
                done = run_status in TERMINAL
                collect(amop, records, names, bounds, extra, final=done)
                export(folder, records, run_status, bounds)
                progress = (run_status, len(records), sum(r["decision"] == "PASS" for r in records.values()))
                if progress != last_progress:
                    print(f"{run_status}: {progress[1]} designs seen, {progress[2]} passing.", flush=True)
                    last_progress = progress
                if done:
                    break
                time.sleep(8)
        except KeyboardInterrupt:
            run_status = "INTERRUPTED"
            print("Stopping AMOP and collecting available designs...", flush=True)
            project.stop()
            collect(amop, records, names, bounds, extra, final=True)
        except Exception:
            run_status = "ERROR"
            try:
                project.stop(wait_for_finished=True)
            except Exception as stop_error:
                print("Could not confirm the project stopped:", stop_error, flush=True)
            raise
        finally:
            best, all_path, best_path = export(folder, records, run_status, bounds)
            sensitivity_csv(folder, records)
            app.save()
    print("All designs:", all_path)
    print("Best-design CSV:", best_path)
    if best:
        b = best[0]
        print(f"Thinnest passing design seen: {b[T]:.6g} mm, E={b[E]:.6g} GPa, "
              f"stress={b[S]:.6g} MPa, deformation={b[U]:.6g} mm. Run status: {run_status}.")
    else:
        print("No passing evaluated design was available. Check the decision column and the AMOP messages.")


def example():
    """Illustrate filtering with a reference-scaled tensile bar. No Ansys license needed."""
    bounds = {E: (180, 220), T: (1.98, 2.42), S: (None, 160), U: (None, 0.025)}
    folder = result_folder("practice_")
    records = {}
    print("PRACTICE ONLY. Reference-scaled estimates with the same axial force and fixed width/length.")
    for i, (t, e) in enumerate([(2.20, 200), (2.10, 180), (2.10, 200), (2.05, 200), (2.08, 200)], 1):
        ratio = 2.20 / t
        row = dict(source="PRACTICE_ESTIMATE", state_id="example", design_id=i,
                   design_status="SUCCEEDED", native_feasible=None)
        row.update({E: e, T: t, S: 150.887 * ratio, U: 0.0226811 * ratio * 200 / e})
        row["decision"] = decision(row, bounds)
        records[i] = row
        print(f"{t:.2f} mm  {e} GPa  {row[S]:.2f} MPa  {row[U]:.5f} mm  {row['decision']}")
    best, _, best_path = export(folder, records, "EXAMPLE", bounds)
    selected = best[0]
    print(f"Thinnest of these example rows: {selected[T]:.2f} mm at {selected[E]:g} GPa.")
    print("Example CSV:", best_path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--example", action="store_true", help="run the APSAM hand example")
    parser.add_argument("--project", type=Path, help="path to a prepared standalone AMOP .opf")
    args = parser.parse_args()
    if args.example:
        example()
        return
    if args.project is None:
        print("APSAM tensile study   1 = run my AMOP project   2 = practice example")
        while (choice := input("Choose [1]: ").strip() or "1") not in {"1", "2"}:
            print("Enter 1 or 2.")
        if choice == "2":
            example()
            return
    template = args.project or pick_file("Select your APSAM AMOP project", ("optiSLang project", "*.opf"))
    if template:
        run_project(template.expanduser().resolve())


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, OSError) as exc:
        raise SystemExit(f"APSAM study: {exc}") from exc
