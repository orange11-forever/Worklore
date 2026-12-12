from typing import Annotated
from uuid import uuid4

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from worklore.db import PACKAGE, ROOT
from worklore.ui.render import render
from worklore.ui.samples import GALLERY_SAMPLES, SHELL_VARIANTS, shell_with_theme
from worklore.ui.security import security_headers
from worklore.ui.shell import Theme, theme_preference

_VALID_THEMES = {"light", "dark", "system"}


def _resolved_theme(request: Request) -> Theme:
    override = request.query_params.get("theme")
    if override in _VALID_THEMES:
        return override  # type: ignore[return-value]
    return theme_preference(request)


def register_dev_ui(app: FastAPI, templates: Jinja2Templates) -> None:
    submit_counts: dict[str, int] = {}

    @app.get("/dev/ui")
    def dev_gallery(request: Request):
        theme = _resolved_theme(request)
        shell = shell_with_theme("multi-owner", theme)
        return render(
            request,
            templates,
            "dev/ui.html",
            {
                "shell": shell,
                "samples": GALLERY_SAMPLES,
                "variants": tuple(SHELL_VARIANTS.keys()),
                "org_switch_action": "/dev/ui/switch",
            },
        )

    @app.get("/dev/ui/shell/{variant}")
    def dev_shell_variant(request: Request, variant: str):
        if variant not in SHELL_VARIANTS:
            raise HTTPException(status_code=404, detail="Unknown shell variant")
        theme = _resolved_theme(request)
        shell = shell_with_theme(variant, theme)
        return render(
            request,
            templates,
            "dev/shell.html",
            {
                "shell": shell,
                "variant": variant,
                "variants": tuple(SHELL_VARIANTS.keys()),
                "org_switch_action": "/dev/ui/switch",
            },
        )

    @app.get("/dev/ui/fragment/{n}")
    def dev_fragment(request: Request, n: int):
        if n not in (1, 2, 3):
            raise HTTPException(status_code=404, detail="Unknown fragment")
        theme = _resolved_theme(request)
        shell = shell_with_theme("single-member", theme)
        return render(
            request,
            templates,
            "dev/fragment.html",
            {
                "shell": shell,
                "n": n,
                "org_switch_action": "/dev/ui/switch",
            },
            block="fragment",
        )

    @app.get("/dev/ui/form")
    def dev_form_page(request: Request, token: str | None = None):
        form_token = token or uuid4().hex
        theme = _resolved_theme(request)
        shell = shell_with_theme("single-member", theme)
        return render(
            request,
            templates,
            "dev/form.html",
            {
                "shell": shell,
                "token": form_token,
                "count": submit_counts.get(form_token, 0),
                "org_switch_action": "/dev/ui/switch",
            },
        )

    @app.post("/dev/ui/form")
    def dev_form_submit(token: Annotated[str, Form(min_length=1, max_length=64)]):
        submit_counts[token] = submit_counts.get(token, 0) + 1
        return RedirectResponse(f"/dev/ui/form?token={token}", status_code=303)

    @app.post("/dev/ui/switch")
    def dev_org_switch(org_id: Annotated[str | None, Form()] = None):
        return RedirectResponse("/dev/ui/shell/multi-owner", status_code=303)


def build_dev_app() -> FastAPI:
    app = FastAPI(title="Worklore UI Gallery", docs_url=None, redoc_url=None, openapi_url=None)
    app.middleware("http")(security_headers)
    templates = Jinja2Templates(directory=PACKAGE / "templates")
    app.mount("/static", StaticFiles(directory=PACKAGE / "static"), name="static")
    brand = PACKAGE / "static" / "brand"
    app.mount("/brand", StaticFiles(directory=brand if brand.is_dir() else ROOT / "docs" / "brand"))
    register_dev_ui(app, templates)
    return app


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(build_dev_app(), host="127.0.0.1", port=8010)
