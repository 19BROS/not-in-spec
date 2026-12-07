"""L2 in the hosted worker: the run's claims, the question writer on FIIT, the shared NLI."""

from dataclasses import dataclass
from pathlib import Path

from notinspec.claims import CallLog, GroundedClaim, load_grounded_claims
from notinspec.crosscheck import K5aResult
from notinspec.jev import NliSource
from notinspec.nli import NliModel
from notinspec.pipeline import (
    CrossChecks,
    GenerationInput,
    Generator,
    LevelSkipped,
    cross_check,
    l2_generator,
)
from notinspec.runner import ModelClient
from notinspec.tasks.l2_writer import L2_WRITER_MODEL, LlmClaimQuestionWriter
from notinspec.tasks.models import GenerationResult


@dataclass(frozen=True)
class HostedL2:
    """Built once per worker. The client and the NLI source are the ones the claims use: one
    rate limit for FIIT, one jev budget per run, and the local NLI model (about 3 GB) is in
    memory once."""

    client: ModelClient
    nli: NliSource

    def nli_for(self, run_id: str, calls: CallLog) -> NliModel:
        """The run's NLI model, for the self-check here and for L2 evaluation."""
        return self.nli.for_run(run_id, calls)

    def cross_check(
        self, run_id: str, folder: Path, calls: CallLog, given: GenerationInput
    ) -> CrossChecks:
        """The run's cross-checks with its claims and NLI (`pipeline.cross_check`). NLI runs
        here, so not in a transaction."""
        return cross_check(given, _claims(folder), self.nli_for(run_id, calls))

    def generator(
        self,
        run_id: str,
        folder: Path,
        calls: CallLog,
        *,
        allowed_models: tuple[str, ...],
        cap: int | None,
        k5a: K5aResult | None = None,
    ) -> Generator:
        """For one run; `folder` is its run folder. Calls an LLM, so not in a transaction.
        `k5a`: the run's K5a result; L2 skips the claims it did not keep."""

        def run(given: GenerationInput) -> GenerationResult:
            if allowed_models and L2_WRITER_MODEL not in allowed_models:
                raise LevelSkipped(f"The project does not allow {L2_WRITER_MODEL}")
            writer = LlmClaimQuestionWriter(self.client, run_id=run_id, calls=calls)
            nli = self.nli_for(run_id, calls)
            return l2_generator(_claims(folder), writer, nli, cap=cap, k5a=k5a)(given)

        return run


def l2_off(given: GenerationInput) -> GenerationResult:
    raise LevelSkipped("Claims are off on this server")


def _claims(folder: Path) -> tuple[GroundedClaim, ...] | None:
    path = folder / "claims.json"
    if not path.is_file():
        return None
    try:
        return load_grounded_claims(path)
    except ValueError as error:
        # the reason is shown on the web: the file's name, not its path on the server
        raise ValueError(str(error).replace(str(path), path.name)) from error
