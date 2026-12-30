from flask import Blueprint

data_management_route = Blueprint("data_management", __name__)

from . import views
