from flask import Flask
from app.db import init_db


def create_app(reset_db: bool = False):
    app = Flask(__name__)
    init_db(reset=reset_db)

    from app.routes import api
    app.register_blueprint(api, url_prefix="/api")

    @app.route("/health")
    def health():
        return {"status": "ok"}

    return app
