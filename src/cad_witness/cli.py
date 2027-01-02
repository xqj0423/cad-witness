"""CAD Witness command-line interface.

Commands:
  cad-witness verify <step_file> --spec <spec_file> [--json] [--output <path>]
                     [--deterministic] [--worker-timeout <sec>]
  cad-witness verify --batch <manifest.json> [--json] [--output <path>] [--deterministic] [--worker-timeout <sec>]

Exit codes:
  0 = PASS
  1 = FAIL
  2 = INPUT_ERROR (missing/corrupt file, invalid spec, non-mm unit)
  3 = UNSUPPORTED (cannot determine: root transfer incomplete, out-of-scope geometry, ambiguity, worker crash/timeout)
  4 = INTERNAL_ERROR (unexpected engine exception)
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Sequence

from . import __version__
from .constants import DEFAULT_WORKER_TIMEOUT_S, VERDICT_TO_EXIT_CODE, CheckStatus, ExitCode, Verdict
from .engine import _empty_checks, _precheck_step_container, _sha256_bytes, load_spec_binding, verify_step
from .report_schema import (
    BatchVerificationReport,
    ErrorEntry,
    InputProvenance,
    VerificationReport,
    format_text_summary,
    serialize_report_json,
    summarize_batch,
)
from .spec_schema import SpecValidationError
from .workers.reuse import BatchWorkers
from .workers.runner import redact_local_text


def _load_batch_pairs(manifest_path: Path, candidate_inputs: list[Path]) -> list[tuple[Path, Path]]:
    if not manifest_path.exists() or not manifest_path.is_file():
        raise FileNotFoundError("Batch manifest does not exist")
    base = manifest_path.parent
    duplicate = False

    def collect_input_paths(pairs: list[tuple[str, object]]) -> dict[str, object]:
        nonlocal duplicate
        result: dict[str, object] = {}
        for key, value in pairs:
            duplicate |= key in result
            if key in {"step", "spec"} and isinstance(value, str) and value.strip() and "\0" not in value:
                path = Path(value)
                candidate_inputs.append(path if path.is_absolute() else base / path)
            result[key] = value
        return result

    raw = json.loads(manifest_path.read_text(encoding="utf-8"), object_pairs_hook=collect_input_paths)
    if duplicate:
        raise ValueError("duplicate JSON key")
    items = raw["cases"] if isinstance(raw, dict) and "cases" in raw else raw
    if not isinstance(items, list) or not items:
        raise ValueError("Batch manifest must be a non-empty JSON list or {'cases': [...]}")
    pairs: list[tuple[Path, Path]] = []
    for idx, entry in enumerate(items):
        if not isinstance(entry, dict) or any(
            not isinstance(entry.get(key), str) or not entry[key].strip() or "\0" in entry[key]
            for key in ("step", "spec")
        ):
            raise ValueError(f"Batch manifest entry #{idx} requires non-empty string paths in 'step' and 'spec'")
        step_p = Path(entry["step"])
        spec_p = Path(entry["spec"])
        if not step_p.is_absolute():
            step_p = base / step_p
        if not spec_p.is_absolute():
            spec_p = base / spec_p
        pairs.append((step_p, spec_p))
    return pairs


def _output_aliases_input(output: Path, inputs: list[Path]) -> bool:
    normalized = os.path.normcase(os.path.realpath(output))
    for source in inputs:
        if normalized == os.path.normcase(os.path.realpath(source)):
            return True
        try:
            if os.path.samefile(output, source):
                return True
        except FileNotFoundError:
            continue
    return False


def _refuse_input_output(output: Path | None, inputs: list[Path]) -> bool:
    if output is not None and _output_aliases_input(output, inputs):
        sys.stderr.write("Error: --output must not refer to a STEP, specification, or batch input file\n")
        return True
    return False


def _write_report_atomic(
    output: Path, text: str, inputs: list[Path], *, create_only: bool = False,
) -> bool:
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=output.parent, suffix=".tmp", delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(text)
        if _refuse_input_output(output, inputs):
            return False
        if create_only:
            try:
                os.link(temporary, output)
            except FileExistsError:
                return False
        else:
            os.replace(temporary, output)
        return True
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _write_json_stdout(text: str) -> None:
    # Match the UTF-8 bytes written by --output, including when stdout is redirected.
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is None:
        sys.stdout.write(text)
    else:
        buffer.write(text.encode("utf-8"))


def _cli_input_error(
    args: argparse.Namespace, code: str, message: str, inputs: list[Path], *,
    write_output: bool = True, create_only: bool = False,
) -> int:
    sys.stderr.write(f"Error: {message}\n")
    if args.json or args.output:
        report = VerificationReport(
            deterministic=args.deterministic,
            inputs=InputProvenance(step_file=Path(args.step).name if args.step else "",
                                   spec_file=Path(args.spec).name if args.spec else ""),
            verdict=Verdict.INPUT_ERROR,
            exit_code=2,
            checks=_empty_checks(CheckStatus.NOT_RUN, "Skipped due to CLI input error"),
            worker_diagnostics={},
            errors=[ErrorEntry(code=code, message=message)],
        )
        report.summary_text = format_text_summary(report)
        result = serialize_report_json(report)
        if args.output and write_output:
            try:
                _write_report_atomic(Path(args.output), result, inputs, create_only=create_only)
            except OSError:
                sys.stderr.write("Error: could not write the input-error report\n")
        _write_json_stdout(result)
    return int(ExitCode.INPUT_ERROR)


def _write_verification_output(
    args: argparse.Namespace, output: Path | None, text: str, inputs: list[Path],
) -> int | None:
    if output is None:
        return None
    try:
        written = _write_report_atomic(output, text, inputs)
    except OSError:
        return _cli_input_error(args, "OUTPUT_WRITE_ERROR", "Cannot write --output report", inputs, write_output=False)
    if not written:
        return _cli_input_error(args, "OUTPUT_INPUT_COLLISION", "--output aliases an input file", inputs,
                                write_output=False)
    return None


def _verify_batch_member(
    step: Path, spec: Path, *, timeout: float, deterministic: bool, batch_workers: BatchWorkers,
) -> VerificationReport:
    binding = None
    step_sha256 = spec_sha256 = None
    try:
        binding = load_spec_binding(spec)
        spec_sha256 = binding.spec_sha256
        report = verify_step(
            step, spec, deterministic=deterministic, worker_timeout_s=timeout,
            spec_binding=binding, batch_workers=batch_workers,
        )
        # Validate the entire member before adding it to the aggregate.
        serialize_report_json(report, spec_binding=binding)
        return report
    except SpecValidationError as exc:
        verdict = Verdict.INPUT_ERROR
        spec_sha256 = exc.spec_sha256
        step_raw, _ = _precheck_step_container(step)
        step_sha256 = _sha256_bytes(step_raw) if step_raw is not None else None
        error = ErrorEntry(code=exc.code, message=redact_local_text(exc.message) or "Invalid specification",
                           field=redact_local_text(exc.field))
    except Exception as exc:
        verdict = Verdict.INTERNAL_ERROR
        error = ErrorEntry(code="CASE_INTERNAL_ERROR", message=f"Verification failed: {type(exc).__name__}")

    report = VerificationReport(
        deterministic=deterministic,
        inputs=InputProvenance(
            step_file=step.name, spec_file=spec.name,
            part_id=redact_local_text(binding.spec.part_id) if binding else None,
            step_sha256=step_sha256, spec_sha256=spec_sha256,
        ),
        verdict=verdict, exit_code=int(VERDICT_TO_EXIT_CODE[verdict]),
        checks=_empty_checks(CheckStatus.NOT_RUN, "Verification did not complete"),
        worker_diagnostics={}, errors=[error],
    )
    report._spec_binding = binding
    report.summary_text = format_text_summary(report)
    return report


def _run_verify(args: argparse.Namespace) -> int:
    output = Path(args.output) if args.output else None
    inputs = [Path(path) for path in (args.step, args.spec) if path]
    pairs: list[tuple[Path, Path]] = []
    t0 = time.perf_counter()
    if args.batch is not None:
        manifest = Path(args.batch)
        inputs.append(manifest)
        try:
            pairs = _load_batch_pairs(manifest, inputs)
        except (OSError, ValueError, RecursionError) as exc:
            message = "Cannot read batch manifest" if isinstance(exc, OSError) else f"Invalid batch manifest: {exc}"
            # A failed manifest parse cannot establish the full set of input paths.
            safe_new_output = output is None or not os.path.lexists(output)
            return _cli_input_error(
                args, "INVALID_BATCH_MANIFEST", message, inputs,
                write_output=safe_new_output and not _refuse_input_output(output, inputs), create_only=True,
            )

    try:
        aliases_input = _refuse_input_output(output, inputs)
    except OSError:
        return _cli_input_error(args, "OUTPUT_WRITE_ERROR", "Cannot access --output or an input path", inputs,
                                write_output=False)
    if aliases_input:
        return _cli_input_error(args, "OUTPUT_INPUT_COLLISION", "--output aliases an input file", inputs,
                                write_output=False)
    try:
        timeout = float(args.worker_timeout)
    except (ValueError, TypeError):
        timeout = math.nan
    if not math.isfinite(timeout) or timeout <= 0:
        return _cli_input_error(args, "INVALID_WORKER_TIMEOUT", "--worker-timeout must be finite and > 0", inputs)
    if args.batch is not None:
        if args.step is not None or args.spec is not None:
            return _cli_input_error(args, "INVALID_VERIFY_ARGUMENTS",
                                    "--batch cannot be combined with positional <step> or --spec", inputs)
        with BatchWorkers() as workers:
            reports = [
                _verify_batch_member(
                    step, spec, timeout=timeout, deterministic=args.deterministic, batch_workers=workers,
                )
                for step, spec in pairs
            ]
        verdict, counts = summarize_batch(reports)
        exit_code = VERDICT_TO_EXIT_CODE[verdict]
        batch_report = BatchVerificationReport(
            deterministic=args.deterministic,
            tool_version=__version__,
            verdict=verdict,
            exit_code=int(exit_code),
            counts=counts,
            reports=reports,
            timing_ms=None if args.deterministic else round((time.perf_counter() - t0) * 1000.0, 2),
        )
        json_text = serialize_report_json(batch_report, spec_bindings=[r.spec_binding for r in reports])
        output_error = _write_verification_output(args, output, json_text, inputs)
        if output_error is not None:
            return output_error
        if args.json or (args.output and verdict == Verdict.INPUT_ERROR):
            _write_json_stdout(json_text)
        else:
            sys.stdout.write(
                f"CAD Witness Batch | Verdict: {verdict.value} (exit {int(exit_code)}) | "
                f"total={counts.total} pass={counts.passed} fail={counts.failed} "
                f"input_err={counts.input_errors} unsupported={counts.unsupported} "
                f"internal_err={counts.internal_errors}\n"
            )
        return int(exit_code)

    if not args.step or not args.spec:
        return _cli_input_error(
            args, "MISSING_VERIFY_INPUT", "Single-file mode requires <step_file> and --spec", inputs,
        )
    report = verify_step(
        args.step,
        args.spec,
        deterministic=args.deterministic,
        worker_timeout_s=timeout,
    )
    json_text = serialize_report_json(report, spec_binding=report.spec_binding)
    output_error = _write_verification_output(args, output, json_text, inputs)
    if output_error is not None:
        return output_error
    if args.json or (args.output and report.verdict == Verdict.INPUT_ERROR):
        _write_json_stdout(json_text)
    else:
        sys.stdout.write(report.summary_text + "\n")
    return report.exit_code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cad-witness",
        description="Independent STEP geometric verification engine.",
    )
    parser.add_argument("--version", action="version", version=f"cad-witness {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_verify = sub.add_parser("verify", help="Verify STEP file(s) against engineering spec(s).")
    p_verify.add_argument("step", nargs="?", default=None, help="Path to STEP file (single mode).")
    p_verify.add_argument("--spec", nargs="?", const="", default=None, help="Path to JSON/YAML spec file.")
    p_verify.add_argument("--batch", nargs="?", const="", default=None, help="Path to batch manifest JSON file.")
    output_format = p_verify.add_mutually_exclusive_group()
    output_format.add_argument("--json", action="store_true", help="Emit canonical JSON report to stdout.")
    output_format.add_argument(
        "--explain", dest="json", action="store_false", help="Print the human-readable verification summary (default)."
    )
    p_verify.add_argument("--output", default=None, help="Write canonical JSON report to file.")
    p_verify.add_argument(
        "--deterministic",
        action="store_true",
        help="Omit wall-clock timing so repeated runs on identical inputs are byte-for-byte identical.",
    )
    p_verify.add_argument(
        "--worker-timeout",
        nargs="?",
        const="",
        default=DEFAULT_WORKER_TIMEOUT_S,
        help=f"Per-worker subprocess timeout in seconds (default {DEFAULT_WORKER_TIMEOUT_S}).",
    )
    p_verify.set_defaults(func=_run_verify)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    arguments = list(sys.argv[1:] if argv is None else argv)
    try:
        args = parser.parse_args(arguments)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 2
        if code == 0:
            return 0
        options = arguments[:arguments.index("--")] if "--" in arguments else arguments
        if "--json" in options:
            flags = argparse.Namespace(json=True, output=None, step=None, spec=None,
                                       deterministic="--deterministic" in options)
            return _cli_input_error(flags, "INVALID_CLI_ARGUMENTS", "Invalid command-line arguments", [],
                                    write_output=False)
        return int(ExitCode.INPUT_ERROR)
    try:
        return int(args.func(args))
    except Exception as exc:
        sys.stderr.write(f"Internal error: {type(exc).__name__}\n")
        return int(ExitCode.INTERNAL_ERROR)


if __name__ == "__main__":
    raise SystemExit(main())
