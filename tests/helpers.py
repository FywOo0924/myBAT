from __future__ import annotations

import base64
import copy
import json
from pathlib import Path
import zipfile


def replay_documents() -> dict[str, dict]:
    specs = base64.b64encode(bytes([3, 4])).decode()
    return {
        "manifest": {
            "formatVersion": 1,
            "gameVersion": "test-game",
            "streamPath": "stream/session.bin",
            "metadataPath": "metadata.json",
            "playersPath": "players.json",
            "replayModelPath": "replay_model.json",
        },
        "metadata": {
            "fightId": 42,
            "mapId": 7,
            "mapName": "TestMap",
            "mapSceneName": "TestScene",
            "lobbyType": "Custom",
            "status": "End",
            "matchDurationSeconds": 200.0,
        },
        "players": {
            "players": [
                {"id": 1, "name": "Alice", "teamSide": "Alpha", "slotIdx": 0, "country": "USA", "online": True},
                {"id": 2, "name": "Bob", "teamSide": "Bravo", "slotIdx": 0, "country": "Russia", "online": False},
            ]
        },
        "replay_model": {
            "ClientVersion": "1.5.0-test",
            "WinnerTeam": 0,
            "VictoryLevel": 50,
            "EloLow": 900.0,
            "EloHigh": 1100.0,
            "Summary": {
                "Participants": [
                    {"Id": 1, "Name": "Alice", "TeamSide": 0, "Country": 2, "Specs": specs, "OldRating": 1000, "NewRating": 1010},
                    {"Id": 2, "Name": "Bob", "TeamSide": 1, "Country": 1, "Specs": "", "OldRating": 1000, "NewRating": 990},
                ]
            },
            "Details": {
                "FightStatistic": {
                    "StartTime": 1000,
                    "EndTime": 1200,
                    "Data": {
                        "1": {
                            "Id": 1, "TeamId": 0, "Name": "Alice", "Destruction": 1,
                            "UnitData": {
                                "10": {
                                    "Id": 501, "SpawnTime": 1010, "DeathTime": 1020,
                                    "Cost": 200, "TotalDamageDealt": 0, "KilledCount": 0,
                                }
                            },
                        },
                        "2": {
                            "Id": 2, "TeamId": 1, "Name": "Bob", "Losses": 1,
                            "UnitData": {
                                "11": {
                                    "Id": 177, "SpawnTime": 1005, "DeathTime": 0,
                                    "Cost": 90, "TotalDamageDealt": 12.5, "KilledCount": 1,
                                }
                            },
                        },
                    },
                },
                "UnitInfos": [
                    {"UnitId": 501, "Options": [8, 9], "Cost": 200},
                    {"UnitId": 177, "Options": [], "Cost": 90},
                ],
                "Units": {
                    "10": {"NetId": 10, "InfoIndex": 0, "ClientId": 1},
                    "11": {"NetId": 11, "InfoIndex": 1, "ClientId": 2},
                },
                "UnitDeaths": [{"Time": 1020, "KillerNetId": 11, "VictimNetId": 10}],
            },
        },
    }


def write_replay(path: Path, documents: dict[str, dict] | None = None) -> Path:
    docs = copy.deepcopy(documents or replay_documents())
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(docs["manifest"]))
        archive.writestr("metadata.json", json.dumps(docs["metadata"]))
        archive.writestr("players.json", json.dumps(docs["players"]))
        archive.writestr("replay_model.json", json.dumps(docs["replay_model"]))
        archive.writestr("stream/session.bin", b"")
    return path
