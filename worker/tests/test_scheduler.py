from notinspec_worker.main import build_scheduler


def test_only_the_queue_and_the_replay_jobs_are_registered() -> None:
    """Runs start only from the Action's uploads (SPEC §11.1): the worker works the queue, and
    on its own timer the calibration replay of new models (docs/SCORING_PLAN.md §5.2)."""
    assert [job.id for job in build_scheduler().get_jobs()] == [
        "queued_runs",
        "calibration_replays",
    ]


def test_the_replay_job_never_raises(monkeypatch) -> None:
    from notinspec_worker import main

    def broken():
        raise RuntimeError("no database")

    monkeypatch.setenv("NOTINSPEC_UPLOADS_ENABLED", "1")
    monkeypatch.setattr(main, "hosted_worker", broken)
    main.calibration_replays()  # logged, not raised
    monkeypatch.setenv("NOTINSPEC_UPLOADS_ENABLED", "0")
    main.calibration_replays()


def test_the_replay_never_runs_beside_a_run_or_while_one_waits(monkeypatch) -> None:
    """The two jobs share one `HostedEvaluation`: `EVALUATION_LOCK` keeps them apart, and the
    replay starts only when no run waits (Damián's review of #229, point 4)."""
    from notinspec_worker import main

    calls = []

    class Service:
        def has_due_runs(self):
            calls.append("due")
            return True

    monkeypatch.setenv("NOTINSPEC_UPLOADS_ENABLED", "1")
    monkeypatch.setattr(main, "hosted_worker", lambda: (Service(), None, object()))
    with main.EVALUATION_LOCK:  # a run is being worked on
        main.calibration_replays()
    assert calls == []
    main.calibration_replays()  # a run waits: no replay
    assert calls == ["due"]
    assert not main.EVALUATION_LOCK.locked()
