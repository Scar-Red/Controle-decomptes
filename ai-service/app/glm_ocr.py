"""Commande historique d’installation des poids GLM-OCR."""

from .db.model_store import download_weights


if __name__ == "__main__":
    print(download_weights())
