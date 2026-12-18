from starlette.testclient import TestClient


def test_internal_reminder_http_route_is_retired(client: TestClient) -> None:
    response = client.post("/internal/reminders/run?mode=daily")
    assert response.status_code == 404


def test_tasks_and_groups_fail_closed_without_auth(client: TestClient) -> None:
    assert client.get("/tasks?group_id=missing").status_code == 401
    assert client.get("/groups").status_code == 401
