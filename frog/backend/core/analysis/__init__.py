from flask import Blueprint

analysis_route = Blueprint("analysis", __name__)

from . import views
