from collections.abc import Callable, Iterator
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates


def _noop_block(_ctx: Any) -> Iterator[str]:
    return iter(())


class _PrimingBlocks(dict[str, list[Callable[..., Iterator[str]]]]):
    """Capture parent block registrations while suppressing block execution."""

    def __init__(self, real: dict[str, list[Callable[..., Iterator[str]]]]) -> None:
        super().__init__()
        self._real = real
        self.has_parent = False

    def setdefault(self, key: str, default: Any = None) -> list[Callable[..., Iterator[str]]]:
        self.has_parent = True
        return self._real.setdefault(key, default if default is not None else [])

    def __getitem__(self, key: str) -> list[Callable[..., Iterator[str]]]:
        return [_noop_block]

    def __contains__(self, key: object) -> bool:
        return key in self._real


def render(
    request: Request,
    templates: Jinja2Templates,
    name: str,
    context: dict,
    *,
    block: str = "main",
    status_code: int = 200,
) -> HTMLResponse:
    if request.headers.get("x-worklore-partial") == "1":
        template = templates.get_template(name)
        ctx = template.new_context(context | {"request": request})
        real_blocks = ctx.blocks
        priming = _PrimingBlocks(real_blocks)
        ctx.blocks = priming
        gen = template.root_render_func(ctx)
        try:
            for chunk in gen:
                if priming.has_parent and chunk.strip():
                    break
        finally:
            gen.close()
            ctx.blocks = real_blocks
        body = "".join(ctx.blocks[block][0](ctx))
        return HTMLResponse(
            body,
            status_code=status_code,
            headers={"Vary": "X-Worklore-Partial"},
        )
    return templates.TemplateResponse(request, name, context, status_code=status_code)
