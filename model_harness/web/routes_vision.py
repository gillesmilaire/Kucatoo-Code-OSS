"""
Vision routes: Qwen text-to-image generation/editing
(``POST /api/vision/query``), image serving (``/images/<filename>``),
and the vision gallery (list/delete/download, ported from KucatooV3
``/gallery``).
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

from flask import Blueprint, jsonify, request, send_from_directory

logger = logging.getLogger(__name__)

bp = Blueprint("vision", __name__)


# Caps mirror the /api/query image upload limits.
VISION_MAX_IMAGES = 4
VISION_MAX_IMAGE_BYTES = 10 * 1024 * 1024

# Gallery: lists images saved under <workspace>/images/ with pagination,
# filename search and sort; multi-delete and zip download of selected
# images. Filenames are validated as plain basenames so no path outside
# the images dir can be reached.
GALLERY_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}
GALLERY_MAX_DOWNLOAD = 100


def _vision_images_dir() -> Path:
    from model_harness.tools.ported import common as ported_common
    return ported_common.get_workspace_root() / "images"


def _safe_image_name(name: str) -> str | None:
    """Return ``name`` if it is a plain image filename, else None."""
    if not isinstance(name, str) or not name:
        return None
    if name != Path(name).name:  # rejects /, \\, and any directory part
        return None
    if name.startswith(".") or ".." in name:
        return None
    if Path(name).suffix.lower() not in GALLERY_IMAGE_EXTS:
        return None
    return name


def _format_file_size(size_bytes: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size_bytes < 1024.0:
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024.0
    return f"{size_bytes:.1f} TB"


@bp.route("/api/vision/query", methods=["POST"])
def api_vision_query():
    from model_harness.tools.ported import imagegen

    body = request.get_json(silent=True) or {}
    prompt = (body.get("prompt") or "").strip()
    if not prompt:
        return jsonify({"ok": False, "error": "Prompt is required."}), 400

    images = body.get("images") or []
    if not isinstance(images, list) or not all(
        isinstance(i, str) for i in images
    ):
        return jsonify({
            "ok": False,
            "error": "images must be a list of base64 data-URL strings.",
        }), 400
    if len(images) > VISION_MAX_IMAGES:
        return jsonify({
            "ok": False,
            "error": f"At most {VISION_MAX_IMAGES} images per request.",
        }), 400
    total_bytes = sum(len(i.encode("utf-8")) for i in images)
    if total_bytes > VISION_MAX_IMAGE_BYTES:
        return jsonify({
            "ok": False,
            "error": (
                f"Image payload too large: {total_bytes} bytes exceeds "
                f"the {VISION_MAX_IMAGE_BYTES}-byte limit."
            ),
        }), 400

    seed = body.get("seed")
    if seed in ("", None):
        seed = None
    else:
        try:
            seed = int(seed)
        except (TypeError, ValueError):
            return jsonify({
                "ok": False, "error": "seed must be an integer."
            }), 400

    result = imagegen.vision_query(
        prompt,
        images,
        size=(body.get("size") or "1328*1328").strip(),
        negative_prompt=(body.get("negative_prompt") or "").strip(),
        seed=seed,
        prompt_extend=bool(body.get("prompt_extend", True)),
        watermark=bool(body.get("watermark", False)),
    )
    if not result["ok"]:
        return jsonify({"ok": False, "error": result["message"],
                        "model": result["model"]})
    return jsonify({
        "ok": True,
        "model": result["model"],
        "message": result["message"],
        "image_url": f"/images/{result['filename']}",
        "saved_path": result["saved_path"],
    })


@bp.route("/images/<path:filename>")
def serve_image(filename):
    from model_harness.tools.ported import common as ported_common
    images_dir = ported_common.get_workspace_root() / "images"
    return send_from_directory(str(images_dir), filename)


@bp.route("/api/vision/gallery")
def api_vision_gallery():
    images_dir = _vision_images_dir()
    page = request.args.get("page", 1, type=int)
    per_page = request.args.get("per_page", 30, type=int)
    search = (request.args.get("q", "") or "").lower()
    sort = request.args.get("sort", "newest")

    per_page = max(1, min(200, per_page))

    entries = []
    if images_dir.is_dir():
        for path in images_dir.iterdir():
            if not path.is_file():
                continue
            if path.suffix.lower() not in GALLERY_IMAGE_EXTS:
                continue
            if search and search not in path.name.lower():
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            width = height = None
            # Skip the dimension probe for large files (same guard as
            # the source gallery) — PIL reads the whole file.
            if st.st_size <= 8 * 1024 * 1024:
                try:
                    from PIL import Image
                    with Image.open(path) as img:
                        width, height = img.size
                except Exception:
                    pass
            entries.append({
                "filename": path.name,
                "url": f"/images/{path.name}",
                "size": st.st_size,
                "size_formatted": _format_file_size(st.st_size),
                "modified": datetime.fromtimestamp(st.st_mtime).strftime(
                    "%Y-%m-%d %H:%M:%S"
                ),
                "modified_timestamp": int(st.st_mtime),
                "width": width,
                "height": height,
            })

    if sort == "name_asc":
        entries.sort(key=lambda e: e["filename"].lower())
    elif sort == "name_desc":
        entries.sort(key=lambda e: e["filename"].lower(), reverse=True)
    elif sort == "oldest":
        entries.sort(key=lambda e: e["modified_timestamp"])
    else:  # "newest" (default, matches the source backend)
        entries.sort(key=lambda e: e["modified_timestamp"], reverse=True)

    total = len(entries)
    total_pages = (total + per_page - 1) // per_page if total else 0
    if page < 1:
        page = 1
    if total_pages and page > total_pages:
        page = total_pages
    start = (page - 1) * per_page
    page_images = entries[start:start + per_page]

    return jsonify({
        "error": False,
        "images": page_images,
        "total": total,
        "page": page,
        "per_page": per_page,
        "total_pages": total_pages,
        "images_path": str(images_dir),
    })


@bp.route("/api/vision/gallery/delete", methods=["POST"])
def api_vision_gallery_delete():
    body = request.get_json(silent=True) or {}
    filenames = body.get("filenames") or []
    if not isinstance(filenames, list) or not filenames:
        return jsonify({
            "error": True, "message": "No images specified"
        }), 400

    images_dir = _vision_images_dir()
    deleted_count = 0
    errors = []
    for name in filenames:
        safe = _safe_image_name(name)
        if safe is None:
            errors.append(f"Security error: invalid filename: {name}")
            continue
        path = images_dir / safe
        if not path.is_file():
            errors.append(f"File not found: {safe}")
            continue
        try:
            path.unlink()
            deleted_count += 1
        except OSError as exc:
            errors.append(f"Error deleting {safe}: {exc}")

    response = {
        "error": False,
        "deleted_count": deleted_count,
        "total_requested": len(filenames),
    }
    if errors:
        response["warnings"] = errors
    return jsonify(response)


@bp.route("/api/vision/gallery/download", methods=["POST"])
def api_vision_gallery_download():
    import io
    import zipfile

    body = request.get_json(silent=True) or {}
    filenames = body.get("filenames") or []
    if not isinstance(filenames, list) or not filenames:
        return jsonify({
            "error": True, "message": "No images specified"
        }), 400
    if len(filenames) > GALLERY_MAX_DOWNLOAD:
        return jsonify({
            "error": True,
            "message": (
                f"Too many images selected "
                f"(max {GALLERY_MAX_DOWNLOAD} per request)"
            ),
        }), 400

    images_dir = _vision_images_dir()
    buf = io.BytesIO()
    added = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in filenames:
            safe = _safe_image_name(name)
            if safe is None:
                continue
            path = images_dir / safe
            if not path.is_file():
                continue
            zf.write(path, arcname=safe)
            added += 1
    if added == 0:
        return jsonify({
            "error": True, "message": "No valid images specified"
        }), 400

    buf.seek(0)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    from flask import send_file
    return send_file(
        buf,
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"selected_images_{stamp}.zip",
    )


__all__ = ["bp"]
