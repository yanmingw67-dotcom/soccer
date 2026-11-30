"""Private P3 model RPC. The database, not the request, authorizes the snapshot."""
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import Field
from sqlalchemy import Engine

from backend.app.config.settings import Settings
from backend.app.db.connection import build_engine
from backend.app.features.prematch import SnapshotEnvelope
from backend.app.features.training import TrainingSnapshot
from backend.app.ingest.contracts import Contract, InputError
from backend.app.modeling.baselines import FAMILIES
from backend.app.prediction.research import predict


class PredictionRequest(Contract):
    code_commit: str = Field(pattern=r"^[a-f0-9]{40}$")
    snapshot: SnapshotEnvelope


def run_models(engine: Engine, request: PredictionRequest) -> dict[str, dict[str, Any]]:
    if request.snapshot.features.target.mode != "LIVE":
        raise InputError("P3_SNAPSHOT_UNAUTHORIZED")
    snapshot = TrainingSnapshot(request.snapshot)
    return {
        family: predict(engine, snapshot, family, request.code_commit, 72189)
        for family in FAMILIES
    }


def create_model_app() -> FastAPI:
    settings = Settings()
    if settings.db_user not in {"fra_model", "fra_modeltest"}:
        raise RuntimeError("P3_PREDICTOR_ROLE_MISMATCH")
    engine = build_engine(settings)
    api = FastAPI(openapi_url=None)

    @api.post("/predict")
    def execute(request: PredictionRequest) -> dict[str, dict[str, Any]]:
        try:
            return run_models(engine, request)
        except InputError as exc:
            raise HTTPException(422, detail={"error_code": exc.code}) from None

    return api
