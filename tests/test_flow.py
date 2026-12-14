
"""Mock-based unit tests for DimensionalDataFlow."""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

import pipeline_dimensional_data as package
import pipeline_dimensional_data.flow as flow_module

from pipeline_dimensional_data.config import DIMENSION_TASKS
from pipeline_dimensional_data.flow import DimensionalDataFlow


START_DATE = "1996-07-04"
END_DATE = "1998-05-06"


@pytest.fixture
def mocked_pipeline(monkeypatch):
    """Replace database-dependent operations with mocks."""

    tasks = Mock(spec=[
        "register_pipeline_run",
        "load_staging",
        "validate_staging",
        "run_dimension_task",
        "run_fact_tasks",
        "complete_pipeline_run",
    ])

    tasks.register_pipeline_run.return_value = {
        "success": True
    }

    tasks.load_staging.return_value = {
        "success": True
    }

    tasks.validate_staging.return_value = {
        "success": True
    }

    tasks.run_dimension_task.return_value = {
        "success": True
    }

    tasks.run_fact_tasks.return_value = {
        "success": True,
        "failed_task": None,
    }

    tasks.complete_pipeline_run.return_value = {
        "success": True
    }

    timeline = Mock()
    timeline.attach_mock(tasks, "tasks")

    @contextmanager
    def fake_run_lock(config):
        timeline.lock_acquired()

        try:
            yield
        finally:
            timeline.lock_released()

    config_loader = Mock(return_value={
        "database": "ORDER_DDS"
    })

    logger_factory = Mock(return_value=Mock())

    monkeypatch.setattr(
        package, "tasks", tasks, raising=False
    )

    monkeypatch.setattr(
        flow_module, "load_db_config", config_loader
    )

    monkeypatch.setattr(
        flow_module, "pipeline_run_lock", fake_run_lock
    )

    monkeypatch.setattr(
        flow_module, "get_logger", logger_factory
    )

    return SimpleNamespace(
        tasks=tasks,
        timeline=timeline,
        config_loader=config_loader,
        logger_factory=logger_factory,
    )


def expected_work_calls(execution_id):
    """Return the required sequence of pipeline tasks."""

    return [
        call.register_pipeline_run(
            execution_id, START_DATE, END_DATE
        ),
        call.load_staging(execution_id),
        call.validate_staging(execution_id),
        *[
            call.run_dimension_task(execution_id, task)
            for task in DIMENSION_TASKS
        ],
        call.run_fact_tasks(
            execution_id, START_DATE, END_DATE
        ),
    ]


def test_successful_pipeline(mocked_pipeline):
    """All tasks execute in the correct dependency order."""

    flow = DimensionalDataFlow()
    result = flow.exec(START_DATE, END_DATE)

    assert result == {
        "success": True,
        "execution_id": flow.execution_id,
        "failed_task": None,
    }

    expected = expected_work_calls(flow.execution_id)

    expected.append(
        call.complete_pipeline_run(
            flow.execution_id, "SUCCESS"
        )
    )

    assert mocked_pipeline.tasks.mock_calls == expected

    mocked_pipeline.tasks.run_fact_tasks.assert_called_once_with(
        flow.execution_id,
        START_DATE,
        END_DATE,
    )

    assert (
        mocked_pipeline.timeline.mock_calls[0]
        == call.lock_acquired()
    )

    assert (
        mocked_pipeline.timeline.mock_calls[-1]
        == call.lock_released()
    )

    mocked_pipeline.logger_factory.assert_called_once_with(
        flow.execution_id
    )


@pytest.mark.parametrize(
    "failed_task",
    [
        "register_pipeline_run",
        "load_staging",
        "validate_staging",
        *[task["task_name"] for task in DIMENSION_TASKS],
        "run_fact_tasks",
    ],
)
def test_pipeline_stops_at_first_failure(
    mocked_pipeline, failed_task
):
    """A failed prerequisite prevents all subsequent work."""

    tasks = mocked_pipeline.tasks

    failure = {
        "success": False,
        "error": "Forced test failure",
    }

    dimension_names = [
        task["task_name"] for task in DIMENSION_TASKS
    ]

    task_names = [
        "register_pipeline_run",
        "load_staging",
        "validate_staging",
        *dimension_names,
        "run_fact_tasks",
    ]

    if failed_task in dimension_names:
        index = dimension_names.index(failed_task)

        tasks.run_dimension_task.side_effect = (
            [{"success": True}] * index + [failure]
        )

    else:
        getattr(tasks, failed_task).return_value = failure

    flow = DimensionalDataFlow()
    result = flow.exec(START_DATE, END_DATE)

    assert result["success"] is False
    assert result["failed_task"] == failed_task
    assert result["execution_id"] == flow.execution_id

    failure_index = task_names.index(failed_task)

    expected = expected_work_calls(
        flow.execution_id
    )[:failure_index + 1]

    if failed_task != "register_pipeline_run":
        expected.append(
            call.complete_pipeline_run(
                flow.execution_id,
                "FAILED",
                error_message=(
                    f"{failed_task}: Forced test failure"
                ),
            )
        )

    assert tasks.mock_calls == expected

    assert (
        mocked_pipeline.timeline.mock_calls[-1]
        == call.lock_released()
    )


@pytest.mark.parametrize(
    "failed_task",
    ["update_fact", "update_fact_error"],
)
def test_fact_pair_failure(mocked_pipeline, failed_task):
    """The flow reports the failed member of the fact pair."""

    mocked_pipeline.tasks.run_fact_tasks.return_value = {
        "success": False,
        "failed_task": failed_task,
        "error": "Fact transaction failed",
    }

    flow = DimensionalDataFlow()
    result = flow.exec(START_DATE, END_DATE)

    assert result["success"] is False
    assert result["failed_task"] == failed_task

    mocked_pipeline.tasks.run_fact_tasks.assert_called_once()

    mocked_pipeline.tasks.complete_pipeline_run.assert_called_once_with(
        flow.execution_id,
        "FAILED",
        error_message=(
            f"{failed_task}: Fact transaction failed"
        ),
    )

    assert (
        mocked_pipeline.timeline.mock_calls[-1]
        == call.lock_released()
    )


def test_success_completion_failure(mocked_pipeline):
    """An audit completion failure must fail the pipeline."""

    mocked_pipeline.tasks.complete_pipeline_run.return_value = {
        "success": False,
        "error": "Could not save completion audit",
    }

    flow = DimensionalDataFlow()
    result = flow.exec(START_DATE, END_DATE)

    assert result["success"] is False

    assert (
        result["failed_task"]
        == "complete_pipeline_run"
    )

    mocked_pipeline.tasks.complete_pipeline_run.assert_called_once_with(
        flow.execution_id, "SUCCESS"
    )

    assert (
        mocked_pipeline.timeline.mock_calls[-1]
        == call.lock_released()
    )


def test_failure_completion_failure(mocked_pipeline):
    """A failure to record FAILED status must be reported."""

    mocked_pipeline.tasks.load_staging.return_value = {
        "success": False,
        "error": "Staging failed",
    }

    mocked_pipeline.tasks.complete_pipeline_run.return_value = {
        "success": False,
        "error": "Audit failed",
    }

    flow = DimensionalDataFlow()
    result = flow.exec(START_DATE, END_DATE)

    assert result["success"] is False

    assert (
        result["failed_task"]
        == "complete_pipeline_run"
    )

    mocked_pipeline.tasks.validate_staging.assert_not_called()
    mocked_pipeline.tasks.run_dimension_task.assert_not_called()
    mocked_pipeline.tasks.run_fact_tasks.assert_not_called()

    assert (
        mocked_pipeline.timeline.mock_calls[-1]
        == call.lock_released()
    )


def test_task_exception_releases_lock(mocked_pipeline):
    """Unexpected task exceptions still release the lock."""

    mocked_pipeline.tasks.load_staging.side_effect = (
        RuntimeError("Unexpected staging exception")
    )

    flow = DimensionalDataFlow()
    result = flow.exec(START_DATE, END_DATE)

    assert result["success"] is False
    assert result["failed_task"] == "load_staging"

    mocked_pipeline.tasks.validate_staging.assert_not_called()

    mocked_pipeline.tasks.complete_pipeline_run.assert_called_once_with(
        flow.execution_id,
        "FAILED",
        error_message="Unexpected staging exception",
    )

    assert (
        mocked_pipeline.timeline.mock_calls[-1]
        == call.lock_released()
    )


def test_unique_execution_ids(mocked_pipeline):
    """Different flow instances must have different UUIDs."""

    first_flow = DimensionalDataFlow()
    second_flow = DimensionalDataFlow()

    assert first_flow.execution_id != second_flow.execution_id


def test_flow_instance_cannot_be_reused(mocked_pipeline):
    """A started instance cannot register the same UUID again."""

    flow = DimensionalDataFlow()

    first_result = flow.exec(START_DATE, END_DATE)

    previous_calls = list(
        mocked_pipeline.tasks.mock_calls
    )

    second_result = flow.exec(START_DATE, END_DATE)

    assert first_result["success"] is True
    assert second_result["success"] is False
    assert second_result["failed_task"] == "instance_reuse"

    assert (
        mocked_pipeline.tasks.mock_calls
        == previous_calls
    )

    mocked_pipeline.tasks.register_pipeline_run.assert_called_once()


@pytest.mark.parametrize(
    "start_date,end_date",
    [
        ("1996-02-30", "1998-05-06"),
        ("1996-7-4", "1998-05-06"),
        ("1996/07/04", "1998-05-06"),
        ("1998-05-06", "1996-07-04"),
        ("invalid", "1998-05-06"),
        ("1996-07-04", "invalid"),
        ("", "1998-05-06"),
        (None, "1998-05-06"),
        ("1996-07-04", None),
        (19960704, "1998-05-06"),
    ],
)
def test_invalid_dates_rejected_before_sql(
    mocked_pipeline, start_date, end_date
):
    """Invalid date arguments must not trigger database work."""

    flow = DimensionalDataFlow()

    result = flow.exec(start_date, end_date)

    assert result["success"] is False
    assert result["failed_task"] == "date_validation"

    mocked_pipeline.config_loader.assert_not_called()

    assert mocked_pipeline.tasks.mock_calls == []
    assert mocked_pipeline.timeline.mock_calls == []
