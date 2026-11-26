from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.errors import ConflictError, NotFoundError, ValidationFailed
from app.models import Build, BuildItem, Component, User
from app.schemas.build import (
    BuildItemOut,
    BuildOut,
    BuildSummary,
    EvaluationOut,
    ItemIn,
    SharedBuildOut,
    ShareOut,
)
from app.security import new_share_token
from app.services.catalog import CatalogService
from app.services.compat import CompatService
from app.services.prices import PriceService

MAX_BUILDS_PER_USER = 100
MAX_ITEMS_PER_BUILD = 30
MAX_QTY = 8


class BuildService:
    """Saved builds, their items, evaluation (compatibility + prices) and sharing."""

    def __init__(
        self,
        db: Session,
        compat: CompatService | None = None,
        prices: PriceService | None = None,
        catalog: CatalogService | None = None,
    ) -> None:
        self.db = db
        self.prices = prices or PriceService(db)
        self.compat = compat or CompatService(db)
        self.catalog = catalog or CatalogService(db, self.prices)

    # ---- evaluation ----

    def resolve_items(self, items: list[ItemIn]) -> list[tuple[Component, int]]:
        """Turn (component_id, qty) pairs into loaded components; unknown ids are an error."""
        components = self.catalog.get_many([i.component_id for i in items])
        missing = [i.component_id for i in items if i.component_id not in components]
        if missing:
            raise ValidationFailed(
                f"Детали не найдены: {', '.join(map(str, missing))}", missing_component_ids=missing
            )
        return [(components[i.component_id], i.qty) for i in items]

    def evaluate(self, items: list[tuple[Component, int]]) -> EvaluationOut:
        """Compatibility report and price summary for a set of parts."""
        return EvaluationOut(
            items=[BuildItemOut(component=self.catalog.to_out(c), qty=qty) for c, qty in items],
            compat=self.compat.check(items),
            pricing=self.prices.calculate(items),
        )

    # ---- reading ----

    def _query(self):
        return select(Build).options(
            selectinload(Build.items).selectinload(BuildItem.component).selectinload(Component.offers)
        )

    @staticmethod
    def _pairs(build: Build) -> list[tuple[Component, int]]:
        return [(item.component, item.qty) for item in build.items]

    def get_owned(self, user: User, build_id: int) -> Build:
        build = self.db.scalar(self._query().where(Build.id == build_id, Build.user_id == user.id))
        if not build:
            raise NotFoundError("Сборка не найдена")
        return build

    def list_for_user(self, user: User) -> list[BuildSummary]:
        builds = self.db.scalars(
            self._query().where(Build.user_id == user.id).order_by(Build.updated_at.desc(), Build.id.desc())
        ).all()
        result = []
        for build in builds:
            pairs = self._pairs(build)
            compat = self.compat.check(pairs)
            result.append(
                BuildSummary(
                    id=build.id,
                    name=build.name,
                    share_token=build.share_token,
                    items_count=sum(qty for _, qty in pairs),
                    compatible=compat.compatible,
                    errors_count=compat.errors_count,
                    warnings_count=compat.warnings_count,
                    min_total=self.prices.calculate(pairs).min_total,
                    created_at=build.created_at,
                    updated_at=build.updated_at,
                )
            )
        return result

    def to_out(self, build: Build) -> BuildOut:
        evaluation = self.evaluate(self._pairs(build))
        return BuildOut(
            id=build.id,
            name=build.name,
            share_token=build.share_token,
            created_at=build.created_at,
            updated_at=build.updated_at,
            **evaluation.model_dump(),
        )

    def get_shared(self, share_token: str) -> SharedBuildOut:
        """Public read-only view of a build by its share token."""
        build = self.db.scalar(self._query().where(Build.share_token == share_token))
        if not build:
            raise NotFoundError("Сборка не найдена или доступ по ссылке закрыт")
        evaluation = self.evaluate(self._pairs(build))
        return SharedBuildOut(name=build.name, updated_at=build.updated_at, **evaluation.model_dump())

    # ---- writing ----

    def _reload(self, build: Build) -> Build:
        self.db.commit()
        self.db.expire_all()
        return self.db.scalar(self._query().where(Build.id == build.id))  # type: ignore[return-value]

    def _set_items(self, build: Build, items: list[ItemIn]) -> None:
        if len(items) > MAX_ITEMS_PER_BUILD:
            raise ValidationFailed(f"В сборке не может быть больше {MAX_ITEMS_PER_BUILD} позиций")
        self.resolve_items(items)  # validates that every component exists
        wanted = {i.component_id: i.qty for i in items}
        for existing in list(build.items):
            if existing.component_id in wanted:
                existing.qty = wanted.pop(existing.component_id)
            else:
                build.items.remove(existing)
        for component_id, qty in wanted.items():
            build.items.append(BuildItem(component_id=component_id, qty=qty))

    def create(self, user: User, name: str, items: list[ItemIn]) -> Build:
        count = len(self.db.scalars(select(Build.id).where(Build.user_id == user.id)).all())
        if count >= MAX_BUILDS_PER_USER:
            raise ConflictError(f"Можно сохранить не больше {MAX_BUILDS_PER_USER} сборок")
        build = Build(user_id=user.id, name=name.strip(), share_token=new_share_token())
        self.db.add(build)
        self._set_items(build, items)
        return self._reload(build)

    def update(self, user: User, build_id: int, name: str | None, items: list[ItemIn] | None) -> Build:
        build = self.get_owned(user, build_id)
        if name is not None:
            build.name = name.strip()
        if items is not None:
            self._set_items(build, items)
        self._touch(build)
        return self._reload(build)

    def delete(self, user: User, build_id: int) -> None:
        self.db.delete(self.get_owned(user, build_id))
        self.db.commit()

    def set_item(self, user: User, build_id: int, component_id: int, qty: int) -> Build:
        """Add a part to the build or change its quantity."""
        build = self.get_owned(user, build_id)
        self.catalog.get(component_id)
        existing = next((i for i in build.items if i.component_id == component_id), None)
        if existing:
            existing.qty = qty
        else:
            if len(build.items) >= MAX_ITEMS_PER_BUILD:
                raise ValidationFailed(f"В сборке не может быть больше {MAX_ITEMS_PER_BUILD} позиций")
            build.items.append(BuildItem(component_id=component_id, qty=qty))
        self._touch(build)
        return self._reload(build)

    def remove_item(self, user: User, build_id: int, component_id: int) -> Build:
        build = self.get_owned(user, build_id)
        existing = next((i for i in build.items if i.component_id == component_id), None)
        if not existing:
            raise NotFoundError("Этой детали нет в сборке")
        build.items.remove(existing)
        self._touch(build)
        return self._reload(build)

    def replace_item(self, user: User, build_id: int, component_id: int, new_component_id: int) -> Build:
        """Swap one part for another, keeping the quantity."""
        build = self.get_owned(user, build_id)
        existing = next((i for i in build.items if i.component_id == component_id), None)
        if not existing:
            raise NotFoundError("Этой детали нет в сборке")
        self.catalog.get(new_component_id)
        if new_component_id != component_id:
            duplicate = next((i for i in build.items if i.component_id == new_component_id), None)
            if duplicate:
                # the new part is already in the build: merge the quantities
                duplicate.qty = min(MAX_QTY, duplicate.qty + existing.qty)
                build.items.remove(existing)
            else:
                qty = existing.qty
                build.items.remove(existing)
                self.db.flush()
                build.items.append(BuildItem(component_id=new_component_id, qty=qty))
        self._touch(build)
        return self._reload(build)

    # ---- sharing ----

    def enable_share(self, user: User, build_id: int, regenerate: bool = False) -> ShareOut:
        build = self.get_owned(user, build_id)
        if regenerate or not build.share_token:
            build.share_token = new_share_token()
            try:
                self.db.commit()
            except IntegrityError as exc:  # astronomically unlikely token collision
                self.db.rollback()
                raise ConflictError("Не удалось создать ссылку, попробуйте ещё раз") from exc
        return ShareOut(share_token=build.share_token, path=f"/b/{build.share_token}")

    def disable_share(self, user: User, build_id: int) -> None:
        build = self.get_owned(user, build_id)
        build.share_token = None
        self.db.commit()

    @staticmethod
    def _touch(build: Build) -> None:
        from datetime import UTC, datetime

        build.updated_at = datetime.now(UTC)
