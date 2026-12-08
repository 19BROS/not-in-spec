from notinspec_worker.main import build_scheduler


def test_only_the_queue_job_is_registered() -> None:
    """Runs start only from the Action's uploads (SPEC §11.1): the worker only works the queue."""
    assert [job.id for job in build_scheduler().get_jobs()] == ["queued_runs"]
