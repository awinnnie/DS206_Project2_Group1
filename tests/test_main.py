"""CLI argument tests for main.py. No flow import, no database connection."""
import pytest

import main


def test_valid_range():
    args = main.parse_args(["--start_date=1998-01-15", "--end_date=1998-02-01"])
    assert args.start_date == "1998-01-15"
    assert args.end_date == "1998-02-01"


def test_same_day_range():
    args = main.parse_args(["--start_date=1997-06-01", "--end_date=1997-06-01"])
    assert args.start_date == args.end_date == "1997-06-01"


def test_unpadded_date_rejected():
    with pytest.raises(SystemExit) as exc:
        main.parse_args(["--start_date=1998-1-2", "--end_date=1998-02-01"])
    assert exc.value.code == 2


def test_impossible_date_rejected():
    with pytest.raises(SystemExit) as exc:
        main.parse_args(["--start_date=1997-02-30", "--end_date=1997-03-01"])
    assert exc.value.code == 2


def test_reversed_range_rejected():
    with pytest.raises(SystemExit) as exc:
        main.parse_args(["--start_date=1998-03-01", "--end_date=1998-02-01"])
    assert exc.value.code == 2


def test_parse_args_does_not_import_flow(monkeypatch):
    import sys
    monkeypatch.delitem(sys.modules, "pipeline_dimensional_data.flow", raising=False)
    main.parse_args(["--start_date=1996-07-04", "--end_date=1998-05-06"])
    assert "pipeline_dimensional_data.flow" not in sys.modules