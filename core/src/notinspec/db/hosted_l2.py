"""L2 in the hosted worker: the run's claims, the question writer on FIIT, the shared NLI model."""

from dataclasses import dataclass
from pathlib import Path

from notinspec.claims import CallLog, GroundedClaim, load_grounded_claims
from notinspec.nli import NliModel
from notinspec.pipeline import (
    GenerationInput,
    Generator,
    LevelSkipped,
    Presenter,
    l2_generator,
    l2_presenter,
)
from notinspec.runner import ModelClient
from notinspec.tasks.l2_writer import L2_WRITER_MODEL, LlmClaimQuestionWriter
from notinspec.tasks.models import GenerationResult


@dataclass(frozen=True)
class HostedL2:
    """Built once per worker. The client and the NLI model are the ones the claims use: one
    rate limit for FIIT, and the NLI model (about 3 GB) is in memory once."""

    client: ModelClient
    nli: NliModel

    def generator(
        self,
        run_id: str,
        folder: Path,
        calls: CallLog,
        *,
        allowed_models: tuple[str, ...],
        cap: int | None,
    ) -> Generator:
        """For one run; `folder` is its run folder. Calls an LLM, so not in a transaction."""

        def run(given: GenerationInput) -> GenerationResult:
            if allowed_models and L2_WRITER_MODEL not in allowed_models:
                raise LevelSkipped(f"The project does not allow {L2_WRITER_MODEL}")
            writer = LlmClaimQuestionWriter(self.client, run_id=run_id, calls=calls)
            return l2_generator(_claims(folder), writer, self.nli, cap=cap)(given)

        return run

    def presenter(self) -> Presenter:
        return l2_presenter(self.nli)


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
