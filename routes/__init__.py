from flask import Flask

from routes.auth_routes import auth_bp
from routes.extract_routes import extract_bp
from routes.analyze_routes import analyze_bp
from routes.structure_routes import structure_bp
from routes.script_routes import script_bp
from routes.upload_routes import upload_bp
from routes.cookie_routes import cookie_bp
from routes.remix_routes import remix_bp
from routes.visual_review_routes import visual_review_bp


def register_routes(app: Flask):
    app.register_blueprint(auth_bp)
    app.register_blueprint(extract_bp)
    app.register_blueprint(analyze_bp)
    app.register_blueprint(structure_bp)
    app.register_blueprint(script_bp)
    app.register_blueprint(upload_bp)
    app.register_blueprint(cookie_bp)
    app.register_blueprint(remix_bp)
    app.register_blueprint(visual_review_bp)
