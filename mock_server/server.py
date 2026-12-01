"""Local FastAPI mock document server simulating valid, missing, and trap NIM responses."""

import argparse
import json
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
import uvicorn

from mock_server.seed_data import DEFAULT_SAMPLE_DIR, seed_sample_data

_MEDIA_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
    "bmp": "image/bmp",
    "tiff": "image/tiff",
    "tif": "image/tiff",
}


def create_app(
    sample_dir: Optional[Path] = None,
    manifest_enabled: bool = True,
    reseed: bool = False,
) -> FastAPI:
    """Create FastAPI mock server application backed by synthetic sample_data."""
    data_dir = sample_dir or DEFAULT_SAMPLE_DIR
    seed_sample_data(data_dir, force=reseed)

    manifest_data: dict[str, dict[str, str]] = json.loads(
        (data_dir / "manifest.json").read_text(encoding="utf-8")
    )
    scenarios: dict[str, str] = json.loads(
        (data_dir / "scenarios.json").read_text(encoding="utf-8")
    )

    app = FastAPI(
        title="Mock Student Document Server",
        description="Local synthetic endpoint for testing Student Document Downloader.",
        version="1.0.0",
    )

    @app.get("/health")
    def health() -> dict[str, object]:
        return {"status": "ok", "manifest_enabled": manifest_enabled}

    @app.get("/manifest")
    def get_manifest() -> dict[str, dict[str, str]]:
        if not manifest_enabled:
            raise HTTPException(status_code=404, detail="Manifest disabled")
        return manifest_data

    @app.get("/manifest/{nim}")
    def get_student_manifest(nim: str) -> dict[str, object]:
        if not manifest_enabled:
            raise HTTPException(status_code=404, detail="Manifest disabled")
        if nim not in manifest_data:
            raise HTTPException(status_code=404, detail=f"No manifest entry for {nim}")
        return {"student": nim, "documents": manifest_data[nim]}

    @app.api_route(
        "/dokrigit/{nim}/{document}-{nim_file}.{extension}",
        methods=["GET", "HEAD"],
    )
    def get_document(
        request: Request, nim: str, document: str, nim_file: str, extension: str
    ) -> Response:
        if nim != nim_file:
            raise HTTPException(status_code=404, detail="NIM mismatch")

        doc_upper = document.upper()
        ext_lower = extension.lower()
        is_head = request.method.upper() == "HEAD"

        scenario = scenarios.get(nim)
        if scenario == "empty_200":
            return Response(
                content=b"",
                status_code=200,
                media_type="application/octet-stream",
                headers={"Content-Length": "0"},
            )
        if scenario == "no_content_204":
            return Response(status_code=204)
        if scenario == "soft_404":
            if doc_upper == "KTP":
                payload = json.dumps({"status": "empty", "data": None, "nim": nim})
                if is_head:
                    return Response(
                        status_code=200,
                        media_type="application/json",
                        headers={"Content-Length": str(len(payload.encode("utf-8")))},
                    )
                return JSONResponse(
                    status_code=200,
                    content={"status": "empty", "data": None, "nim": nim},
                )
            html_body = f"<html><body><h1>No document found for {nim}</h1></body></html>"
            if is_head:
                return Response(
                    status_code=200,
                    media_type="text/html",
                    headers={"Content-Length": str(len(html_body.encode("utf-8")))},
                )
            return HTMLResponse(status_code=200, content=html_body)
        if scenario == "not_found_404":
            raise HTTPException(status_code=404, detail="Document not found")

        file_path = data_dir / nim / f"{doc_type_or_name(doc_upper)}-{nim}.{ext_lower}"
        if not file_path.is_file():
            raise HTTPException(status_code=404, detail="Document not found")

        media_type = _MEDIA_TYPES.get(ext_lower, "application/octet-stream")
        if is_head:
            return Response(
                status_code=200,
                media_type=media_type,
                headers={"Content-Length": str(file_path.stat().st_size)},
            )

        return FileResponse(path=file_path, media_type=media_type)

    return app


def doc_type_or_name(doc_upper: str) -> str:
    return doc_upper


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run local mock student document server.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="Bind port (default: 8000)")
    parser.add_argument(
        "--no-manifest",
        action="store_true",
        help="Disable /manifest endpoints to simulate extension_fallback evaluation",
    )
    parser.add_argument(
        "--reseed",
        action="store_true",
        help="Regenerate mock_server/sample_data before starting",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    app = create_app(manifest_enabled=not args.no_manifest, reseed=args.reseed)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
