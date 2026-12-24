import pytest
import yaml
from fastapi.testclient import TestClient

import sentidos.sistema_periferico as sp
from core import consentimiento


@pytest.fixture
def isolated_gateway(tmp_path, monkeypatch):
    """Isolate config/arranque.yaml and reset sensory consent state for deterministic tests."""
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    arr_path = config_dir / "arranque.yaml"
    initial_cfg = {
        "modos_mock": {
            "ejecutor_izquierdo": False,
            "habla_parietal": False,
            "imaginacion_occipital": True,
            "lancedb_manager": True,
            "oido_parietal": False,
            "protocolo_intriga": True,
            "vision_parietal": False,
        }
    }
    arr_path.write_text(yaml.safe_dump(initial_cfg), encoding="utf-8")

    monkeypatch.setenv("VISION_DATA_DIR", str(tmp_path))

    published_events = []

    async def fake_publish_event(topic: str, data: dict) -> bool:
        published_events.append((topic, data))
        return True

    monkeypatch.setattr(sp.gateway, "publish_event", fake_publish_event)
    sp.gateway.active_websockets.clear()

    client = TestClient(sp.app)
    return client, arr_path, published_events


def test_get_sentidos_permisos_initial_state(isolated_gateway):
    client, _, _ = isolated_gateway
    resp = client.get("/api/sentidos/permisos")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "success"
    assert body["requiere_consentimiento"] is True
    assert set(body["permisos"].keys()) == {
        "vision_parietal",
        "oido_parietal",
        "habla_parietal",
        "ejecutor_izquierdo",
    }
    for key, item in body["permisos"].items():
        assert item["sentido"] == key
        assert item["estado"] == "pending"
        assert item["requiere_aprobacion"] is True
        assert item["mock"] is False
        assert item["activo_real"] is True


def test_senses_missing_from_the_config_are_shown_as_real(isolated_gateway):
    client, arr_path, _ = isolated_gateway
    arr_path.write_text("modos_mock:\n  oido_parietal: true\n", encoding="utf-8")

    permisos = client.get("/api/sentidos/permisos").json()["permisos"]

    assert permisos["oido_parietal"]["activo_real"] is False
    assert permisos["ejecutor_izquierdo"]["activo_real"] is True


def test_post_sentidos_permisos_individual_accept_and_deny(isolated_gateway):
    client, arr_path, published_events = isolated_gateway

    # Deny ejecutor_izquierdo -> should switch to mock=True
    resp_deny = client.post(
        "/api/sentidos/permisos",
        json={"sentido": "ejecutor_izquierdo", "decision": "deny"},
    )
    assert resp_deny.status_code == 200
    data_deny = resp_deny.json()
    assert data_deny["permisos"]["ejecutor_izquierdo"]["estado"] == "denied"
    assert data_deny["permisos"]["ejecutor_izquierdo"]["mock"] is True
    assert data_deny["permisos"]["ejecutor_izquierdo"]["activo_real"] is False

    saved_cfg = yaml.safe_load(arr_path.read_text(encoding="utf-8"))
    assert saved_cfg["modos_mock"]["ejecutor_izquierdo"] is True

    # Accept vision_parietal -> should keep mock=False and estado=accepted
    resp_accept = client.post(
        "/api/sentidos/permisos",
        json={"sentido": "vision_parietal", "decision": "accept"},
    )
    assert resp_accept.status_code == 200
    data_accept = resp_accept.json()
    assert data_accept["permisos"]["vision_parietal"]["estado"] == "accepted"
    assert data_accept["permisos"]["vision_parietal"]["mock"] is False
    assert data_accept["permisos"]["vision_parietal"]["activo_real"] is True

    topics = [t for t, _ in published_events]
    assert "canal.seguridad.permiso_sentidos" in topics
    assert "system" in topics


def test_post_sentidos_permisos_todos_and_websocket_broadcast(isolated_gateway):
    client, arr_path, _ = isolated_gateway

    with client.websocket_connect("/ws", headers={"Origin": "http://127.0.0.1:8000"}) as ws:
        # Deny all senses (Modo Seguro)
        resp_all_deny = client.post(
            "/api/sentidos/permisos",
            json={"sentido": "todos", "decision": "deny"},
        )
        assert resp_all_deny.status_code == 200
        body = resp_all_deny.json()
        assert body["requiere_consentimiento"] is False
        for item in body["permisos"].values():
            assert item["estado"] == "denied"
            assert item["mock"] is True

        ws_msg = ws.receive_json()
        assert ws_msg["topic"] == "canal.seguridad.permiso_sentidos"
        assert ws_msg["data"]["action"] == "permiso_actualizado"
        assert ws_msg["data"]["decision"] == "deny"

        # Now trigger a permission request notification via /api/sentidos/solicitar_permiso
        resp_req = client.post(
            "/api/sentidos/solicitar_permiso",
            json={"sentido": "oido_parietal", "motivo": "Prueba de activación de micrófono"},
        )
        assert resp_req.status_code == 200
        ws_req_msg = ws.receive_json()
        assert ws_req_msg["topic"] == "canal.seguridad.permiso_sentidos"
        assert ws_req_msg["data"]["action"] == "solicitud_permiso"
        assert ws_req_msg["data"]["sentido"] == "oido_parietal"
        assert ws_req_msg["data"]["permisos"]["oido_parietal"]["estado"] == "pending"

    saved_cfg = yaml.safe_load(arr_path.read_text(encoding="utf-8"))
    assert all(saved_cfg["modos_mock"][s] is True for s in sp.PERIPHERAL_SENSES_META)


def test_post_sentidos_permisos_validation_errors(isolated_gateway):
    client, _, _ = isolated_gateway
    r1 = client.post("/api/sentidos/permisos", json={"sentido": "invalido", "decision": "accept"})
    assert r1.status_code == 400

    r2 = client.post("/api/sentidos/permisos", json={"sentido": "vision_parietal", "decision": "maybe"})
    assert r2.status_code == 400


def test_decisions_reach_the_senses(isolated_gateway):
    """The senses read the stored decision, not the gateway's memory."""
    client, _, _ = isolated_gateway
    assert consentimiento.has_consent("oido_parietal") is False

    client.post("/api/sentidos/permisos", json={"sentido": "oido_parietal", "decision": "accept"})
    assert consentimiento.has_consent("oido_parietal") is True
    assert consentimiento.has_consent("vision_parietal") is False

    client.post("/api/sentidos/solicitar_permiso", json={"sentido": "oido_parietal"})
    assert consentimiento.has_consent("oido_parietal") is False


def test_a_denial_applies_even_when_the_config_cannot_be_saved(isolated_gateway, monkeypatch):
    client, _, _ = isolated_gateway
    client.post("/api/sentidos/permisos", json={"sentido": "todos", "decision": "accept"})

    def broken_dump(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(sp.yaml, "safe_dump", broken_dump)
    resp = client.post("/api/sentidos/permisos", json={"sentido": "todos", "decision": "deny"})

    assert resp.status_code == 500
    assert consentimiento.has_consent("vision_parietal") is False
