"""Registro central de Blueprints de la aplicación Flask."""

from backend.routes.admin import admin_bp
from backend.routes.catalog import catalog_bp
from backend.routes.checkout import checkout_bp
from backend.routes.public import public_bp
from backend.routes.webhooks import webhooks_bp

ALL_BLUEPRINTS = (public_bp, catalog_bp, checkout_bp, admin_bp, webhooks_bp)
