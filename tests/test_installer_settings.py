"""Installer settings stay free of engines that are not already on disk."""

from pathlib import Path

from sonora_config import read_settings
from sonora_installer import save_settings


def test_save_settings_skips_a_missing_flash_cli_and_can_queue_acestep(tmp_path):
    songs = tmp_path / "songs"
    songs.mkdir()
    flash = tmp_path / "empty-flash"
    flash.mkdir()
    save_settings(songs, flash_install_dir=flash, models_dir=tmp_path / "unused-models", setup_acestep=True)
    settings = read_settings()
    assert settings["output_dir"] == str(songs)
    assert settings["pending_acestep_setup"] is True
    assert settings.get("flash_exe") != str(flash / "acemusic.exe")
    assert "flash_license_accepted" not in settings or settings.get("flash_license_accepted") is not True
