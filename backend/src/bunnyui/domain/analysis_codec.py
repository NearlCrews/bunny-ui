"""Store calculated evidence and answers as JSON, and read them back as the same types.

The types decide everything. A value that does not fit its type is an error, so stored
evidence can never gain a field or a meaning that the calculation did not give it.
"""

import types
from dataclasses import fields, is_dataclass
from datetime import UTC, datetime
from enum import Enum
from functools import cache
from typing import Any, Literal, TypeAliasType, Union, cast, get_args, get_origin, get_type_hints


def to_json(value: object) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, str):
        return value
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: to_json(getattr(value, field.name)) for field in _stored(type(value))}
    if isinstance(value, dict):
        return {str(key): to_json(item) for key, item in cast(dict[Any, Any], value).items()}
    if isinstance(value, (tuple, list)):
        return [to_json(item) for item in cast(tuple[Any, ...], value)]
    raise TypeError("this value cannot be stored")


def from_json[T](kind: type[T], value: object) -> T:
    return cast(T, _read(kind, value))


@cache
def _stored(kind: type) -> tuple[Any, ...]:
    return tuple(field for field in fields(kind) if field.init)


@cache
def _hints(kind: type) -> dict[str, Any]:
    return get_type_hints(kind)


def _read(kind: Any, value: object) -> object:
    while isinstance(kind, TypeAliasType):
        kind = kind.__value__
    origin = get_origin(kind)
    if origin in {Union, types.UnionType}:
        return _choice(get_args(kind), value)
    if origin is Literal:
        if value not in get_args(kind):
            raise ValueError("unknown value")
        return value
    if origin in {tuple, list}:
        return _sequence(origin, get_args(kind), value)
    if origin is dict:
        _key, item = get_args(kind)
        return {key: _read(item, entry) for key, entry in _mapping(value).items()}
    if isinstance(kind, type):
        if is_dataclass(kind):
            return _record(kind, _mapping(value))
        if issubclass(kind, Enum):
            return kind(value)
        if kind is datetime and isinstance(value, str):
            return datetime.fromisoformat(value)
        if kind is float and type(value) in {int, float}:
            return float(cast(float, value))
        if type(value) is kind:
            return value
    raise ValueError("unexpected value")


def _mapping(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("unexpected value")
    return cast(dict[str, Any], value)


def _sequence(origin: Any, items: tuple[Any, ...], value: object) -> object:
    if not isinstance(value, list):
        raise ValueError("unexpected value")
    listed = cast(list[object], value)
    if origin is tuple and items[-1] is not Ellipsis:
        return tuple(_read(kind, item) for kind, item in zip(items, listed, strict=True))
    return cast(object, origin(_read(items[0], item) for item in listed))


def _record(kind: type, value: dict[str, Any]) -> object:
    names = {field.name for field in _stored(kind)}
    if set(value) != names:
        raise ValueError("unexpected fields")
    hints = _hints(kind)
    return kind(**{name: _read(hints[name], value[name]) for name in names})


def _choice(kinds: tuple[Any, ...], value: object) -> object:
    if value is None and types.NoneType in kinds:
        return None
    for kind in kinds:
        try:
            return _read(kind, value)
        except ValueError, TypeError, KeyError:
            continue
    raise ValueError("unexpected value")
