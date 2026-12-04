"""Resolve an object's :data:`ada.base.ifc_types.IFC_ENTITY_KEY` against the schema being written.

The decision lives in the backend-neutral ``ada.cadit.ifc.plan.classes``; this module only answers
its schema questions from ifcopenshell's schema wrapper."""

from __future__ import annotations

from dataclasses import dataclass

from ada.cadit.ifc.plan.classes import IfcEntityChoice, resolve_entity_choice

__all__ = ["IfcEntityChoice", "IfcOpenShellSchemaInfo", "resolve_ifc_entity"]


def _schema_keys(f) -> list[str]:
    keys = [str(getattr(f, "schema_identifier", "") or "").upper(), str(f.schema or "").upper()]
    return [k for k in dict.fromkeys(keys) if k]


def _declaration(f, entity: str):
    import ifcopenshell.ifcopenshell_wrapper as wrapper

    schema = wrapper.schema_by_name(getattr(f, "schema_identifier", None) or f.schema)
    try:
        return schema.declaration_by_name(entity)
    except Exception:  # noqa: BLE001 - an unknown name raises a wrapper-specific error
        return None


def _is_element(decl) -> bool:
    cursor = decl
    while cursor is not None:
        if cursor.name() == "IfcElement":
            return True
        cursor = cursor.supertype()
    return False


def _predefined_items(decl) -> tuple[str, ...] | None:
    for attr in decl.all_attributes():
        if attr.name() == "PredefinedType":
            return tuple(attr.type_of_attribute().declared_type().enumeration_items())
    return None


@dataclass
class IfcOpenShellSchemaInfo:
    """``plan.classes.IfcSchemaInfo`` answered from the schema of the ifcopenshell file ``f``."""

    f: object

    @classmethod
    def for_schema(cls, schema: str) -> "IfcOpenShellSchemaInfo":
        """Answers for ``schema`` by name, without an ifcopenshell file (the native writer's use)."""
        from types import SimpleNamespace

        return cls(SimpleNamespace(schema_identifier=schema, schema=schema))

    @property
    def schema_keys(self) -> list[str]:
        return _schema_keys(self.f)

    def element_entity(self, entity: str) -> str | None:
        decl = _declaration(self.f, entity) if entity else None
        if decl is None or not hasattr(decl, "is_abstract") or decl.is_abstract() or not _is_element(decl):
            return None
        return decl.name()

    def predefined_items(self, entity: str) -> tuple[str, ...] | None:
        decl = _declaration(self.f, entity)
        return _predefined_items(decl) if decl is not None else None

    def enum_items(self, enum: str) -> frozenset[str]:
        try:
            decl = _declaration(self.f, enum)
            return frozenset(decl.enumeration_items()) if decl is not None else frozenset()
        except Exception:  # noqa: BLE001 - not an enumeration
            return frozenset()


def resolve_ifc_entity(metadata: dict | None, f) -> IfcEntityChoice | None:
    """The entity ``metadata`` asks for in the schema of ``f``, or None to write the default
    (``plan.classes.resolve_entity_choice``)."""
    return resolve_entity_choice(metadata, IfcOpenShellSchemaInfo(f))
