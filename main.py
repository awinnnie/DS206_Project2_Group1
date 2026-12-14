"""CLI entrypoint for the dimensional data pipeline.

Usage (locally or inside the Docker pipeline container):
    python main.py --start_date=YYYY-MM-DD --end_date=YYYY-MM-DD

Exit code 0 = success, 1 = pipeline failure, 2 = invalid arguments.
"""
import argparse
import sys
from datetime import date, datetime

DATE_FORMAT = "%Y-%m-%d"


def valid_date(value: str) -> str:
    """argparse type: accept only canonical, real YYYY-MM-DD dates (e.g. 1998-01-02, not 1998-1-2)."""
    try:
        parsed = datetime.strptime(value, DATE_FORMAT)
    except ValueError:
        raise argparse.ArgumentTypeError(f"Invalid date '{value}'. Use YYYY-MM-DD.")
    if parsed.date().isoformat() != value:
        raise argparse.ArgumentTypeError(f"Invalid date '{value}'. Use zero-padded YYYY-MM-DD.")
    return value


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Load data/raw_data_source.xlsx into the ORDER_DDS dimensional data store."
    )
    parser.add_argument("--start_date", required=True, type=valid_date,
                        help="First OrderDate of the fact ingestion window (YYYY-MM-DD, inclusive).")
    parser.add_argument("--end_date", required=True, type=valid_date,
                        help="Last OrderDate of the fact ingestion window (YYYY-MM-DD, inclusive).")
    args = parser.parse_args(argv)
    # Compare real dates, never strings
    if date.fromisoformat(args.start_date) > date.fromisoformat(args.end_date):
        parser.error("--start_date must be on or before --end_date.")
    return args


def main(argv=None) -> int:
    args = parse_args(argv)  # invalid dates stop here, before any SQL runs

    # Imported after argument checks so a bad CLI call fails fast without touching the database.
    from pipeline_dimensional_data.flow import DimensionalDataFlow

    flow = DimensionalDataFlow()
    print(f"Run {flow.execution_id}: window {args.start_date} to {args.end_date}")
    result = flow.exec(args.start_date, args.end_date)

    if result.get("success"):
        print(f"Run {result['execution_id']} finished successfully.")
        return 0

    print(
        f"Run {result.get('execution_id')} FAILED at task '{result.get('failed_task')}'. "
        "See logs/logs_dimensional_data_pipeline.txt and audit.task_logs."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())