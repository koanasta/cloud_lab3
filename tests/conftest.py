import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "functions", "app"))
os.environ.setdefault("API_KEY", "test-key")
os.environ.setdefault("AWS_DEFAULT_REGION", "eu-central-1")
