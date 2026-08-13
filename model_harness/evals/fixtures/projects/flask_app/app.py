"""MiniCalc — a tiny Flask demo app."""

from flask import Flask, request

app = Flask(__name__)


@app.get("/")
def index():
    return "Welcome to MiniCalc!"


@app.get("/hello/<name>")
def hello(name):
    return f"Hello, {name}!"


@app.get("/sum")
def sum_route():
    a = request.args.get("a", "0")
    b = request.args.get("b", "0")
    return str(a + b)


if __name__ == "__main__":
    app.run(debug=True)
