import pytest

from app import commons, source


def test_public_domain_audio_only():
    payload = {
        "query": {
            "pages": {
                "1": {
                    "title": "File:Demo audio.ogg",
                    "imageinfo": [
                        {
                            "url": "https://upload.wikimedia.org/wikipedia/commons/demo.ogg",
                            "size": 100,
                            "extmetadata": {"LicenseShortName": {"value": "CC0"}},
                        }
                    ],
                }
            }
        }
    }
    assert commons.original(payload, "File:Demo_audio.ogg")[1] == "Demo_audio.ogg"
    with pytest.raises(source.Problem):
        commons.original(payload, "File:Other.ogg")
    payload["query"]["pages"]["1"]["imageinfo"][0]["extmetadata"]["LicenseShortName"][
        "value"
    ] = "CC BY-SA"
    with pytest.raises(source.Problem):
        commons.original(payload, "File:Demo_audio.ogg")


def test_commons_link():
    assert (
        commons.title_from_link(
            "https://commons.wikimedia.org/wiki/File:Demo_audio.ogg"
        )
        == "File:Demo_audio.ogg"
    )
    with pytest.raises(source.Problem):
        commons.title_from_link("https://commons.wikimedia.org/wiki/Category:Music")
