from pathlib import Path

import pytest

import image_store


def test_resolve_image_path_rejects_escape(tmp_path):
    with pytest.raises(ValueError, match="超出"):
        image_store.resolve_image_path(tmp_path / "images", "../outside.png")


def test_remove_unused_images_keeps_used_and_removes_unused(tmp_path):
    images = tmp_path / "images"
    images.mkdir()
    used = images / "used.png"
    unused = images / "unused.png"
    used.write_bytes(b"used")
    unused.write_bytes(b"unused")

    removed = image_store.remove_unused_images(
        images,
        ["used.png", "unused.png", "unused.png"],
        used_filenames=["used.png"],
    )

    assert used.exists()
    assert not unused.exists()
    assert removed == [unused.resolve()]


def test_remove_unused_images_never_deletes_outside_directory(tmp_path):
    images = tmp_path / "images"
    images.mkdir()
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"safe")

    removed = image_store.remove_unused_images(images, ["../outside.png"])

    assert removed == []
    assert outside.read_bytes() == b"safe"
