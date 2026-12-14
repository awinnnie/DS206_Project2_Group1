
"""Orchestration of the dimensional data pipeline."""

from datetime import date

from logger import get_logger
from utils import (
    generate_uuid,
    load_db_config,
    pipeline_run_lock,
)
from pipeline_dimensional_data.config import (
    CONFIG_FILE,
    DIMENSION_TASKS,
)


class DimensionalDataFlow:
    """Execute one complete dimensional data pipeline run."""

    def __init__(self):
        self.execution_id = generate_uuid()
        self.logger = get_logger(self.execution_id)
        self._started = False

    def _result(self, success, failed_task=None):
        """Return the standard pipeline result."""
        return {
            "success": success,
            "execution_id": self.execution_id,
            "failed_task": failed_task,
        }

    @staticmethod
    def _validate_dates(start_date, end_date):
        """Validate canonical YYYY-MM-DD dates and their order."""
        if not isinstance(start_date, str):
            raise ValueError("start_date must be a string.")

        if not isinstance(end_date, str):
            raise ValueError("end_date must be a string.")

        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)

        if start.isoformat() != start_date:
            raise ValueError(
                "start_date must use YYYY-MM-DD format."
            )

        if end.isoformat() != end_date:
            raise ValueError(
                "end_date must use YYYY-MM-DD format."
            )

        if start > end:
            raise ValueError(
                "start_date must be on or before end_date."
            )

    @staticmethod
    def _require_success(result, task_name):
        """Raise an exception if a task reports failure."""
        if not isinstance(result, dict):
            raise RuntimeError(
                f"{task_name} returned an invalid result."
            )

        if result.get("success") is not True:
            error = result.get("error") or "Unknown task error"
            raise RuntimeError(f"{task_name}: {error}")

    def exec(self, start_date, end_date):
        """Run staging, validation, dimensions and fact tasks."""

        # A started flow instance must never be reused.
        if self._started:
            self.logger.error(
                "This flow instance has already been used."
            )
            return self._result(False, "instance_reuse")

        # Validate dates before configuration or database access.
        try:
            self._validate_dates(start_date, end_date)
        except (ValueError, TypeError) as exc:
            self.logger.error("Invalid dates: %s", exc)
            return self._result(False, "date_validation")

        self._started = True

        self.logger.info(
            "Pipeline started. Date window: %s to %s",
            start_date,
            end_date,
        )

        failed_task = "load_db_config"

        try:
            db_config = load_db_config(CONFIG_FILE)

            failed_task = "pipeline_run_lock"

            # Hold the warehouse lock for the complete run.
            with pipeline_run_lock(db_config):

                failed_task = "task_import"

                # Import tasks only after early validation.
                from pipeline_dimensional_data import tasks

                registered = False

                try:
                    # 1. Register the pipeline execution.
                    failed_task = "register_pipeline_run"

                    result = tasks.register_pipeline_run(
                        self.execution_id,
                        start_date,
                        end_date,
                    )

                    self._require_success(result, failed_task)
                    registered = True

                    self.logger.info("Pipeline run registered.")

                    # 2. Load the raw staging tables.
                    failed_task = "load_staging"

                    result = tasks.load_staging(
                        self.execution_id
                    )

                    self._require_success(result, failed_task)

                    self.logger.info(
                        "Staging load completed."
                    )

                    # 3. Validate the staged data.
                    failed_task = "validate_staging"

                    result = tasks.validate_staging(
                        self.execution_id
                    )

                    self._require_success(result, failed_task)

                    self.logger.info(
                        "Staging validation completed."
                    )

                    # 4. Load dimensions in dependency order.
                    for task in DIMENSION_TASKS:
                        failed_task = task["task_name"]

                        self.logger.info(
                            "Starting dimension task: %s",
                            failed_task,
                        )

                        result = tasks.run_dimension_task(
                            self.execution_id,
                            task,
                        )

                        self._require_success(
                            result,
                            failed_task,
                        )

                        self.logger.info(
                            "Dimension task completed: %s",
                            failed_task,
                        )

                    # 5. Execute fact and fact_error atomically.
                    failed_task = "run_fact_tasks"

                    result = tasks.run_fact_tasks(
                        self.execution_id,
                        start_date,
                        end_date,
                    )

                    if isinstance(result, dict):
                        if result.get("success") is not True:
                            failed_task = (
                                result.get("failed_task")
                                or "run_fact_tasks"
                            )

                    self._require_success(result, failed_task)

                    self.logger.info(
                        "Fact and fact_error tasks completed."
                    )

                except Exception as exc:
                    self.logger.error(
                        "Pipeline failed at %s: %s",
                        failed_task,
                        exc,
                    )

                    # Record failure only if registration succeeded.
                    if registered:
                        try:
                            completion = tasks.complete_pipeline_run(
                                self.execution_id,
                                "FAILED",
                                error_message=str(exc),
                            )

                            self._require_success(
                                completion,
                                "complete_pipeline_run",
                            )

                        except Exception as audit_error:
                            self.logger.error(
                                "Failed to record pipeline failure: %s",
                                audit_error,
                            )

                            return self._result(
                                False,
                                "complete_pipeline_run",
                            )

                    return self._result(False, failed_task)

                # 6. Mark the successful run as completed.
                failed_task = "complete_pipeline_run"

                completion = tasks.complete_pipeline_run(
                    self.execution_id,
                    "SUCCESS",
                )

                self._require_success(
                    completion,
                    failed_task,
                )

                # An exception during lock release is also a failure.
                failed_task = "pipeline_run_lock"

            self.logger.info(
                "Pipeline completed successfully."
            )

            return self._result(True)

        except Exception as exc:
            self.logger.error(
                "Pipeline failed at %s: %s",
                failed_task,
                exc,
            )

            return self._result(False, failed_task)
