import os

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.path.join(BASE_DIR, "db.sqlite3"),
    }
}
INSTALLED_APPS = ["schedule"]
SECRET_KEY = "not-a-secret-key-for-offline-task"
ROOT_URLCONF = "schedule_service.urls"
USE_TZ = False
