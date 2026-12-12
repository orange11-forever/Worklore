from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates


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
        gen = template.root_render_func(ctx)
        try:
            for chunk in gen:
                if chunk.strip():
                    break
        finally:
            gen.close()
        body = "".join(ctx.blocks[block][0](ctx))
        return HTMLResponse(
            body,
            status_code=status_code,
            headers={"Vary": "X-Worklore-Partial"},
        )
    return templates.TemplateResponse(request, name, context, status_code=status_code)
