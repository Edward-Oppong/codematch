"""Historical football data ingestion (football-data.co.uk CSVs)."""
from .importer import LEAGUES, fetch_and_import, import_csv_text, parse_csv

__all__ = ["LEAGUES", "parse_csv", "import_csv_text", "fetch_and_import"]
