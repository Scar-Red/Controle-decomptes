"""Entrées, appels au moteur et tableaux des notebooks de vérification."""

import base64
import json
import subprocess
from collections import Counter
from collections.abc import Mapping
from decimal import Decimal, localcontext
from html import escape
from pathlib import Path
from unicodedata import normalize

from IPython.display import HTML, display


RACINE = Path(__file__).resolve().parents[1]
FORMATS = {
    "bordereau": {".xlsx"},
    "decompte": {".pdf"},
    "facture": {".pdf"},
}
SEVERITES = {"ERREUR": "ERREUR", "BLOCAGE": "BLOCAGE", "ECART": "BLOCAGE", "REVUE": "ALERTE", "ALERTE": "ALERTE"}
COULEURS = {
    "CONFORME": ("#edf8ef", "#205635"),
    "ALERTE": ("#fff5da", "#673900"),
    "BLOCAGE": ("#ffe9e8", "#851e24"),
    "ERREUR": ("#f1e9fa", "#49286e"),
}
COLONNES = ("Ligne", "Code", "Contrôle", "Observé", "Attendu", "Statut", "Justification")

# Ce programme fixe s’exécute dans le conteneur web et appelle le service documentaire du projet.
PROGRAMME_MOTEUR = """
import base64
import json
import sys
from io import BytesIO

from app.utils.files import FileStore
from app.services.workflow import (
    INVOICE_CONTROL_PATH, STATEMENT_CONTROL_PATH, STATEMENT_EXTRACTION_TIMEOUT,
    DocumentControl, HT_TOLERANCE, WorkflowError, evaluate_invoice,
)

message = json.load(sys.stdin.buffer)
control = DocumentControl(FileStore('/tmp'))
try:
    if message['action'] == 'extraire':
        route = {'bordereau': '/extract-board', 'decompte': STATEMENT_CONTROL_PATH, 'facture': INVOICE_CONTROL_PATH}
        prolonged = message['type_document'] == 'decompte' and message.get('ocr_prolonge', False)
        result = control.extract_upload(
            message['nom'], BytesIO(base64.b64decode(message['contenu'])),
            route[message['type_document']],
            params={'strict_ocr': 'true'} if prolonged else None,
            timeout=STATEMENT_EXTRACTION_TIMEOUT if prolonged else None,
        )
    elif message['action'] == 'verifier':
        result = control.check(message['lignes'], message['contrat'], message['precedent'], message['totaux'])
    else:
        statut, result = evaluate_invoice(message['champs'], message['observations'])
        result = {'statut': statut, 'ht_tolerance': str(HT_TOLERANCE), **result}
except WorkflowError as error:
    print(json.dumps({'erreur': str(error)}))
else:
    print(json.dumps({'resultat': result}))
"""


class ErreurSimulation(RuntimeError):
    """Le moteur ou une pièce nécessaire à la simulation est indisponible."""


def executer_phase(phase: int, variables: dict) -> None:
    """Exécute les cellules Python d’une phase du projet dans le noyau courant."""
    nom = {2: "02_quantites_et_montants.ipynb", 3: "03_totaux_et_facture.ipynb"}[phase]
    chemin = RACINE / "notebooks" / nom
    with chemin.open(encoding="utf-8-sig") as fichier:
        cellules = json.load(fichier)["cells"]
    for numero, cellule in enumerate(cellules, 1):
        if cellule["cell_type"] == "code":
            source = "".join(cellule["source"])
            exec(compile(source, f"{chemin} (cellule {numero})", "exec"), variables)


def moteur(action, **parametres):
    message = json.dumps({"action": action, **parametres}).encode("utf-8")
    try:
        appel = subprocess.run(
            ["docker", "compose", "exec", "-T", "web", "python", "-c", PROGRAMME_MOTEUR],
            cwd=RACINE, input=message, capture_output=True,
            timeout=660 if parametres.get("type_document") == "decompte" else 270, check=False,
        )
    except FileNotFoundError as error:
        raise ErreurSimulation("Docker est introuvable. Démarrez Docker Desktop pour lancer les contrôles.") from error
    except subprocess.TimeoutExpired as error:
        raise ErreurSimulation("Le moteur local a dépassé le délai de traitement.") from error
    if appel.returncode:
        raise ErreurSimulation("Le moteur local est indisponible. Vérifiez les services avec docker compose ps.")
    try:
        reponse = json.loads(appel.stdout)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ErreurSimulation("Le moteur local a renvoyé une réponse illisible.") from error
    if "erreur" in reponse:
        raise ErreurSimulation(reponse["erreur"])
    return reponse["resultat"]


def nom_piece(piece):
    if not piece:
        return ""
    nom = piece["name"] if isinstance(piece, Mapping) else str(piece)
    return Path(nom.replace("\\", "/")).name


def charger(piece, type_document, *, ocr_prolonge=False):
    """Lit une pièce jointe Jupyter ou un chemin local et renvoie les champs reconnus."""
    if not piece:
        return None
    nom = nom_piece(piece)
    if Path(nom).suffix.lower() not in FORMATS[type_document]:
        formats = ", ".join(sorted(FORMATS[type_document]))
        return {"erreur": f"{nom} doit être au format {formats}."}
    try:
        if isinstance(piece, Mapping):
            contenu = piece["content"]
        else:
            source = RACINE / Path(piece).expanduser()
            with source.open("rb") as fichier:
                contenu = fichier.read(20 * 1024 * 1024 + 1)
        if not contenu or len(contenu) > 20 * 1024 * 1024:
            return {"erreur": f"{nom} est vide ou dépasse 20 Mio."}
        return moteur(
            "extraire", type_document=type_document, nom=nom, ocr_prolonge=ocr_prolonge,
            contenu=base64.b64encode(contenu).decode("ascii"),
        )
    except OSError:
        return {"erreur": f"Impossible de lire {nom}."}
    except ErreurSimulation as error:
        return {"erreur": str(error)}


def demander_pieces(lancer):
    """Affiche le formulaire de dépôt et démarre la chaîne dans le même noyau."""
    import ipywidgets as widgets

    champs = (
        ("bordereau", "Bordereau de prix (.xlsx)", "bordereau"),
        ("decompte", "Décompte à vérifier", "decompte"),
        ("precedent", "Dernier décompte validé (si disponible)", "decompte"),
        ("facture", "Facture du décompte", "facture"),
    )
    fichiers = {
        cle: widgets.FileUpload(accept=",".join(sorted(FORMATS[format_piece])), description="Joindre")
        for cle, _, format_piece in champs
    }
    premier = widgets.Checkbox(description="Premier décompte du marché", indent=False)
    bouton = widgets.Button(description="Lancer les trois contrôles", button_style="primary", layout=widgets.Layout(width="auto"))
    sortie = widgets.Output()

    @sortie.capture(clear_output=True, wait=True)
    def traiter(_):
        pieces = {cle: widget.value[0] if widget.value else None for cle, widget in fichiers.items()}
        if any(pieces[cle] is None for cle in ("bordereau", "decompte", "facture")):
            afficher_tableau("Pièces à joindre", [
                entree(libelle, "ERREUR", "Cette pièce est requise pour démarrer.")
                for cle, libelle, _ in champs if cle != "precedent" and pieces[cle] is None
            ])
            return
        if premier.value and pieces["precedent"] is not None:
            afficher_tableau("Référence du report", [
                entree("Décompte précédent", "ERREUR", "Choisissez le premier décompte ou joignez un décompte antérieur."),
            ])
            return
        bouton.disabled = True
        try:
            lancer(pieces, premier.value)
        finally:
            for widget in fichiers.values():
                widget.value = ()
            bouton.disabled = False

    bouton.on_click(traiter)
    form = widgets.VBox([
        *(widgets.HBox([widgets.Label(libelle), fichiers[cle]]) for cle, libelle, _ in champs),
        premier, bouton, sortie,
    ])
    display(form)
    return form


def code_normalise(code):
    return normalize("NFC", code.strip().upper()) if code else ""


def entree(controle, statut, motif, *, ligne=None, code=None, observe=None, attendu=None):
    return dict(zip(COLONNES, (ligne, code, controle, observe, attendu, statut, motif)))


def resultat(controle, observe, attendu, motif, *, anomalie=None, manque=None, ligne=None, code=None):
    if anomalie:
        return entree(
            controle, SEVERITES[anomalie["severity"]], anomalie["message"], ligne=ligne, code=code,
            observe=anomalie.get("observed") if anomalie.get("observed") is not None else observe,
            attendu=anomalie.get("expected") if anomalie.get("expected") is not None else attendu,
        )
    return entree(
        controle, "ALERTE" if manque else "CONFORME", manque or motif,
        ligne=ligne, code=code, observe=observe, attendu=attendu,
    )


def emplacement_ligne(numero, ligne):
    page = ligne.get("page")
    return f"{numero} · page {page}" if page else numero


def extraction_decompte(document, titre):
    constats = []
    for anomalie in document.get("issues", ()):
        preuve = anomalie.get("evidence", {})
        emplacement = emplacement_ligne(preuve.get("line"), preuve) if preuve.get("line") else None
        if emplacement is None and preuve.get("page"):
            emplacement = f"Page {preuve['page']}"
        constats.append(entree(
            titre, "ALERTE", anomalie["message"], ligne=emplacement, code=anomalie.get("code"),
        ))
    return constats


def anomalie_document(document, libelle, *, lecture=False):
    if document is None:
        return [entree(libelle, "ERREUR", f"Joignez {libelle.lower()} pour effectuer ce contrôle.")]
    if document.get("erreur"):
        return [entree(libelle, "ERREUR", document["erreur"])]
    if lecture and not document.get("lines"):
        return [entree(libelle, "ERREUR", "Aucune prestation exploitable dans la pièce jointe.")]
    return []


def anomalies_par_cle(lignes, *, contrat=(), precedent=None, totaux=None):
    anomalies = moteur("verifier", lignes=lignes, contrat=list(contrat), precedent=precedent, totaux=totaux)
    return {(item["rule"], item["evidence"].get("line", item["evidence"].get("page"))): item for item in anomalies}


def verifier_bordereau(bordereau, decompte):
    constats = anomalie_document(decompte, "Le décompte", lecture=True)
    if decompte:
        constats.extend(extraction_decompte(decompte, "Lecture du décompte"))
    erreurs_bordereau = anomalie_document(bordereau, "Le bordereau", lecture=True)
    if bordereau:
        erreurs_bordereau.extend(entree("Lecture du bordereau", "ERREUR", raison) for raison in bordereau.get("issues", ()))
    if erreurs_bordereau or not decompte or not decompte.get("lines"):
        return constats + erreurs_bordereau

    lignes = decompte["lines"]
    contrat = [
        {champ: ligne[champ] for champ in ("code", "quantity", "unit_price")}
        for ligne in bordereau["lines"]
    ]
    references = {code_normalise(ligne["code"]): ligne for ligne in contrat}
    valeurs_contractuelles = [
        {champ: ligne.get(champ) for champ in ("code", "quantity", "unit_price")} for ligne in lignes
    ]
    try:
        anomalies = anomalies_par_cle(valeurs_contractuelles, contrat=contrat)
    except ErreurSimulation as error:
        return constats + [entree("Contrôle du bordereau", "ERREUR", str(error))]

    for numero, ligne in enumerate(lignes, 1):
        code = ligne.get("code")
        lieu = emplacement_ligne(numero, ligne)
        reference = references.get(code_normalise(code))
        constats.append(resultat(
            "RM-01 · Code", code, reference["code"] if reference else None,
            "Code présent dans le bordereau.", anomalie=anomalies.get(("RM-01", numero)),
            manque="Confirmez le code sur l’original." if not code else None, ligne=lieu, code=code,
        ))
        if repetition := anomalies.get(("RM-02", numero)):
            constats.append(resultat("RM-02 · Unicité", None, None, "", anomalie=repetition, ligne=lieu, code=code))
        if reference is None:
            continue
        for regle, champ, nom in (("RM-09", "quantity", "Quantité du marché"), ("RM-03", "unit_price", "Prix unitaire HT")):
            valeur = ligne.get(champ)
            constats.append(resultat(
                f"{regle} · {nom}", valeur, reference[champ], "Valeur conforme au bordereau.",
                anomalie=anomalies.get((regle, numero)),
                manque="Valeur du décompte à confirmer." if valeur is None else None, ligne=lieu, code=code,
            ))
    return constats


def verifier_quantites(decompte, precedent, *, premier, nom_precedent):
    constats = anomalie_document(decompte, "Le décompte", lecture=True)
    if constats:
        return constats
    reference = None
    rapport_disponible = premier or bool(precedent and precedent.get("lines"))
    if premier and precedent is not None:
        rapport_disponible = False
        constats.append(entree("Cumul de référence", "ERREUR", "Renseignez soit un décompte précédent, soit le premier décompte."))
    elif precedent is not None:
        constats.extend(anomalie_document(precedent, "Le décompte précédent", lecture=True))
        constats.extend(extraction_decompte(precedent, "Lecture du décompte précédent"))
        if rapport_disponible:
            reference = {
                "source": nom_precedent[:250],
                "lines": [
                    {"code": ligne["code"], "cumulative_quantity": ligne.get("cumulative_quantity"),
                     "unit_price": ligne.get("unit_price")}
                    for ligne in precedent["lines"] if code_normalise(ligne.get("code"))
                ],
            }
            rapport_disponible = bool(reference["lines"])

    lignes = decompte["lines"]
    try:
        anomalies = anomalies_par_cle(lignes, precedent=reference)
    except ErreurSimulation as error:
        return constats + [entree("Contrôle des quantités", "ERREUR", str(error))]
    controles = (
        ("RM-04", "Quantité précédente", "previous_quantity", ("code",),
         "Report du cumul du décompte précédent." if not premier else "Quantité précédente à zéro pour le premier décompte."),
        ("RM-05", "Quantité cumulée", "cumulative_quantity", ("previous_quantity", "month_quantity"),
         "La quantité cumulée égale la quantité précédente plus la quantité du mois."),
        ("RM-06", "Montant HT", "amount", ("cumulative_quantity", "unit_price"),
         "Le montant HT respecte la tolérance de 100 DH sur le produit du cumul par le prix unitaire HT."),
    )
    for numero, ligne in enumerate(lignes, 1):
        lieu = emplacement_ligne(numero, ligne)
        for regle, titre, champ, dependances, motif in controles:
            valeur = ligne.get(champ)
            anomalie = anomalies.get((regle, numero))
            manque = None
            if regle == "RM-04" and not rapport_disponible:
                manque = "Joignez le décompte précédent validé ou indiquez qu’il s’agit du premier décompte."
                anomalie = None
            elif valeur is None or any(ligne.get(champ_requis) in (None, "") for champ_requis in dependances):
                manque = "Confirmez les valeurs de cette ligne sur l’original."
            attendu = None if anomalie or manque else valeur
            if regle == "RM-05" and all(ligne.get(cle) is not None for cle in dependances):
                if Decimal(ligne["previous_quantity"]) == Decimal(ligne["month_quantity"]):
                    continue
            if regle == "RM-06" and attendu is not None:
                with localcontext() as contexte:
                    contexte.prec = 60
                    attendu = format(Decimal(ligne["cumulative_quantity"]) * Decimal(ligne["unit_price"]), "f")
            constats.append(resultat(
                f"{regle} · {titre}", valeur, attendu, motif,
                anomalie=anomalie, manque=manque, ligne=lieu, code=ligne.get("code"),
            ))
    return constats


def comparer_totaux(decompte):
    constats = anomalie_document(decompte, "Le décompte", lecture=True)
    if constats:
        return constats, None
    lignes = decompte["lines"]
    declares = {total.get("page"): total.get("amount_ht") for total in decompte.get("totals", ())}
    montants_par_ligne = [{"page": ligne.get("page"), "amount": ligne.get("amount")} for ligne in lignes]
    try:
        anomalies = anomalies_par_cle(montants_par_ligne, totaux=decompte.get("totals", []))
    except ErreurSimulation as error:
        return [entree("Total HT du décompte", "ERREUR", str(error))], None

    anomalies_total = {page: item for (regle, page), item in anomalies.items() if regle == "RM-08"}
    pages_conformes = {}
    for page in dict.fromkeys((*declares, *anomalies_total)):
        observe = declares.get(page)
        concernes = [ligne for ligne in lignes if page is None or ligne.get("page") == page]
        montants = [ligne.get("amount") for ligne in concernes]
        manque = "Un montant HT de ligne est indisponible dans ce périmètre." if None in montants else None
        anomalie = anomalies_total.get(page)
        attendu = None if anomalie or manque or not montants else format(sum(map(Decimal, montants)), "f")
        constats.append(resultat(
            "RM-08 · Somme des montants HT", observe, attendu,
            "Le total inscrit respecte la tolérance de 100 DH sur la somme des montants HT.",
            anomalie=anomalie, manque=manque, ligne=f"Total de la page {page}" if page is not None else "Total du décompte",
        ))
        if not anomalie and not manque and observe is not None:
            pages_conformes[page] = Decimal(observe)

    if None in pages_conformes:
        return constats, pages_conformes[None]
    if {ligne.get("page") for ligne in lignes} <= pages_conformes.keys():
        return constats, sum(pages_conformes.values(), Decimal(0))
    return constats, None


def verifier_facture(decompte, facture):
    constats, total_decompte = comparer_totaux(decompte)
    if facture is None:
        return constats + [entree("Facture", "ALERTE", "Vérification du TTC en attente de la facture.")]
    if erreurs := anomalie_document(facture, "La facture"):
        return constats + erreurs
    try:
        controle = moteur("facture", champs=facture["fields"], observations=facture.get("issues", []))
    except ErreurSimulation as error:
        return constats + [entree("Contrôle de la facture", "ERREUR", str(error))]

    champs = controle["fields"]
    ecarts_facture = {
        "Le montant de TVA déclaré diffère du montant calculé à partir du taux.",
        "Le total TTC déclaré diffère de la somme du HT et de la TVA.",
    }
    for motif in controle["issues"]:
        if motif in ecarts_facture:
            continue
        constats.append(entree("Lecture de la facture", "ALERTE", motif, ligne="Facture"))
    ht_facture = champs.get("amount_ht")
    tolerance_ht = Decimal(controle["ht_tolerance"])
    comparaisons = [
        ("HT facture et décompte", ht_facture, total_decompte, "Tolérance de 100 DH sur le HT.", tolerance_ht),
        ("TVA au taux indiqué", champs.get("vat_amount"), controle.get("expected_vat"), "TVA = HT × taux / 100, arrondie au centime.", Decimal(0)),
        ("TTC facture", champs.get("amount_ttc"), controle.get("expected_ttc"), "TTC = HT + TVA.", Decimal(0)),
    ]
    ht_hors_tolerance = ht_facture is not None and total_decompte is not None and abs(Decimal(ht_facture) - total_decompte) > tolerance_ht
    if ht_hors_tolerance:
        try:
            rapprochement = moteur(
                "facture", champs={**champs, "amount_ht": format(total_decompte, "f")}, observations=[],
            )
        except ErreurSimulation as error:
            constats.append(entree("TTC sur le HT du décompte", "ERREUR", str(error), ligne="Facture"))
        else:
            comparaisons.append((
                "TTC sur le HT du décompte", champs.get("amount_ttc"), rapprochement.get("expected_ttc"),
                "TTC = total HT vérifié du décompte + TVA.", Decimal(0),
            ))
    for titre, observe, attendu, verification, tolerance in comparaisons:
        if titre == "TVA au taux indiqué" and (champs.get("vat_rate") is None or observe is None):
            continue
        if observe is None or attendu is None:
            statut, justification = "ALERTE", "Une valeur nécessaire à la comparaison reste à confirmer."
        elif abs(Decimal(observe) - Decimal(attendu)) > tolerance:
            statut, justification = "BLOCAGE", f"L’écart dépasse la tolérance applicable. {verification}"
        else:
            statut, justification = "CONFORME", verification
        constats.append(entree(titre, statut, justification, ligne="Facture", observe=observe, attendu=attendu))
    return constats


def afficher_tableau(titre, resultats):
    compte = Counter(item["Statut"] for item in resultats)
    recapitulatif = " · ".join(f"{nom} {compte[nom]}" for nom in COULEURS)
    entetes = "".join(f'<th scope="col">{colonne}</th>' for colonne in COLONNES)
    lignes = []
    for item in resultats:
        fond, texte = COULEURS[item["Statut"]]
        cellules = "".join(
            f'<td>{escape(str(item[colonne])) if item[colonne] is not None else "—"}</td>' for colonne in COLONNES
        )
        lignes.append(f'<tr style="background:{fond};color:{texte}">{cellules}</tr>')
    display(HTML(
        f'<h3>{escape(titre)}</h3><p>{recapitulatif}</p><div style="overflow-x:auto"><table>'
        f'<thead><tr>{entetes}</tr></thead><tbody>{"".join(lignes)}</tbody></table></div>'
    ))


EXEMPLE_BORDEREAU = {
    "lines": [
        {"code": "A101", "quantity": "30", "unit_price": "100"},
        {"code": "B202", "quantity": "12", "unit_price": "50"},
    ],
    "issues": [],
}
EXEMPLE_DECOMPTE = {
    "lines": [
        {"code": "A101", "unit": "m3", "page": 1, "quantity": "30", "unit_price": "100",
         "previous_quantity": "4", "month_quantity": "2", "cumulative_quantity": "6", "amount": "600"},
        {"code": "B202", "unit": "m2", "page": 1, "quantity": "13", "unit_price": "55",
         "previous_quantity": "3", "month_quantity": "2", "cumulative_quantity": "6", "amount": "320"},
        {"code": "X999", "unit": "u", "page": 1, "quantity": "5", "unit_price": "40",
         "previous_quantity": "0", "month_quantity": "2", "cumulative_quantity": "2", "amount": "80"},
    ],
    "totals": [{"page": 1, "amount_ht": "1000"}],
    "issues": [],
}
EXEMPLE_PRECEDENT = {"lines": [
    {"code": "A101", "cumulative_quantity": "4"}, {"code": "B202", "cumulative_quantity": "2"},
], "issues": []}
EXEMPLE_FACTURE = {
    "fields": {"amount_ht": "995", "vat_rate": "20", "vat_amount": "199", "amount_ttc": "1190"},
    "issues": [],
}
