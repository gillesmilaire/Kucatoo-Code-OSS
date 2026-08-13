import pytest

from app import app


@pytest.fixture()
def client():
    return app.test_client()


def test_index(client):
    assert client.get("/").get_data(as_text=True) == "Welcome to MiniCalc!"


def test_hello(client):
    assert client.get("/hello/Ada").get_data(as_text=True) == "Hello, Ada!"


def test_sum_adds_numbers(client):
    assert client.get("/sum?a=2&b=3").get_data(as_text=True) == "5"
