from sqlalchemy.ext.asyncio import AsyncSession

from app.config import config, resolve_auto_model
from app.models import SettingsRow
from app.schemas import RuntimeSettings


async def get_settings(session: AsyncSession) -> RuntimeSettings:
    row = await session.get(SettingsRow, 1)
    if row is None:
        auto = resolve_auto_model()
        s = RuntimeSettings(
            default_model=auto if config.default_model == "auto" else config.default_model,
            orchestrator_model=auto if config.orchestrator_model == "auto" else config.orchestrator_model,
        )
        session.add(SettingsRow(id=1, data=s.model_dump()))
        await session.commit()
        return s
    # Merge so settings (and guards) added in newer versions get their defaults.
    data = {**RuntimeSettings().model_dump(), **row.data}
    data["guards"] = {**RuntimeSettings().model_dump()["guards"], **(row.data.get("guards") or {})}
    data["ax"] = {**RuntimeSettings().model_dump()["ax"], **(row.data.get("ax") or {})}
    return RuntimeSettings(**data)


async def update_settings(session: AsyncSession, new: RuntimeSettings) -> RuntimeSettings:
    row = await session.get(SettingsRow, 1)
    if row is None:
        session.add(SettingsRow(id=1, data=new.model_dump()))
    else:
        row.data = new.model_dump()
    await session.commit()
    return new
