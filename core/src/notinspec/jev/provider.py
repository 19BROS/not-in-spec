"""Which NLI a process uses: `NLI_PROVIDER=jev|local` (default `jev`; SPEC §6.4, §8).

- `jev`: on the FIIT proxy (needs FIIT_API_KEY): `JevStated` for grounding, `JevNli` (V0) for
  K2, K5a and L2. Built per run, because they log to the run's call log and charge the run's
  budget (`NOTINSPEC_JEV_COST_CAP_USD`, default 1 $).
- `local`: today's DeBERTa wanli on the CPU (`TransformersNli`, needs `notinspec[nli]` and the
  cached weights): the fallback for the live demo (docs/JEV_MIGRATION.md). One model for every
  run of the process and every stage, grounding included (argmax, as before jev).

The code never switches on its own: a run uses the provider it started with, and a jev that
fails stops the run. Switching is an env change and a restart; the stages record which model
decided (`nli_model` in their versions).
"""

import os
import threading
from collections.abc import Mapping
from typing import Literal, Protocol

from notinspec.claims.store import CallLog
from notinspec.jev.client import COST_CAP_ENV, JEV, Budget, JevClient
from notinspec.jev.nli import JevNli
from notinspec.jev.stated import JevStated
from notinspec.nli import NliModel, TransformersNli

type Provider = Literal["jev", "local"]
PROVIDERS: tuple[Provider, ...] = ("jev", "local")
PROVIDER_ENV = "NLI_PROVIDER"
DEFAULT_PROVIDER: Provider = "jev"


class NliSource(Protocol):
    provider: Provider

    def for_run(self, run_id: str, calls: CallLog) -> NliModel:
        """The NLI model of K2, K5a and L2 for one run; `calls` is the run's call log."""
        ...

    def stated_for_run(self, run_id: str, calls: CallLog) -> NliModel:
        """The model claim grounding decides with, for one run (it may be a `SectionNli`)."""
        ...


class LocalNliSource:
    """The local model, loaded once and shared by every run (about 3 GB in memory)."""

    provider: Provider = "local"

    def __init__(self, model: NliModel) -> None:
        self.model = model

    def for_run(self, run_id: str, calls: CallLog) -> NliModel:
        return self.model

    def stated_for_run(self, run_id: str, calls: CallLog) -> NliModel:
        return self.model


class JevNliSource:
    """One HTTP client for the process; per run a budget, and a `JevNli` or `JevStated` per
    stage. Every `for_run` and `stated_for_run` of the same run shares its budget (claims, L2
    generation and L2 evaluation of one hosted run). The budgets live in memory: a worker
    restarted in the middle of a run starts it from 0."""

    provider: Provider = "jev"

    def __init__(self, client: JevClient, cost_cap_usd: float | None = None) -> None:
        self.client = client
        self.cost_cap_usd = cost_cap_usd or client.config.cost_cap_usd
        self._budgets: dict[str, Budget] = {}
        self._lock = threading.Lock()

    def budget(self, run_id: str) -> Budget:
        with self._lock:
            if run_id not in self._budgets:
                self._budgets[run_id] = Budget(self.cost_cap_usd)
            return self._budgets[run_id]

    def for_run(self, run_id: str, calls: CallLog) -> NliModel:
        return JevNli(self.client, run_id=run_id, calls=calls, budget=self.budget(run_id))

    def stated_for_run(self, run_id: str, calls: CallLog) -> NliModel:
        return JevStated(self.client, run_id=run_id, calls=calls, budget=self.budget(run_id))


def nli_provider(environ: Mapping[str, str] | None = None) -> Provider:
    """`NLI_PROVIDER`, or the default; ValueError for anything else."""
    env = os.environ if environ is None else environ
    value = env.get(PROVIDER_ENV, "").strip().lower() or DEFAULT_PROVIDER
    for provider in PROVIDERS:
        if value == provider:
            return provider
    raise ValueError(f"{PROVIDER_ENV} must be one of {', '.join(PROVIDERS)}, not {value!r}")


def cost_cap(environ: Mapping[str, str] | None = None) -> float:
    """`NOTINSPEC_JEV_COST_CAP_USD`, or the default (1 $ per run)."""
    env = os.environ if environ is None else environ
    value = env.get(COST_CAP_ENV, "").strip()
    if not value:
        return JEV.cost_cap_usd
    try:
        cap = float(value)
    except ValueError:
        raise ValueError(f"{COST_CAP_ENV} must be a number of dollars, not {value!r}") from None
    if cap <= 0:
        raise ValueError(f"{COST_CAP_ENV} must be positive, not {value!r}")
    return cap


def nli_source(environ: Mapping[str, str] | None = None) -> NliSource:
    """The source `NLI_PROVIDER` names, ready to use: the local model is loaded here, so a
    missing extra or model (`NliUnavailable`) and a missing key (`JevError`) stop a run before
    any LLM call."""
    env = os.environ if environ is None else environ
    if nli_provider(env) == "local":
        model = TransformersNli()
        model.load()
        return LocalNliSource(model)
    return JevNliSource(JevClient.from_env(environ=env), cost_cap(env))
