"""
Bot d'alerte logement : surveille Bien'ici, PAP, Orpi et Inli
et envoie chaque nouvelle annonce sur Telegram.

Utilisation :
    python bot.py                 # une vérification puis s'arrête (mode GitHub Actions)
    python bot.py --boucle 300    # vérifie toutes les 300 secondes (mode PC / serveur)
    python bot.py --chat-id       # affiche votre identifiant Telegram (configuration)
    python bot.py --test-telegram # envoie un message de test
"""

import argparse
import html
import json
import os
import re
import sys
import time
import unicodedata
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
import yaml
from bs4 import BeautifulSoup
from curl_cffi import requests as cffi_requests

DOSSIER = Path(__file__).resolve().parent
FICHIER_CONFIG = DOSSIER / "config.yaml"
FICHIER_VUES = DOSSIER / "annonces_vues.json"
JOURS_CONSERVATION = 60  # on oublie les annonces vues il y a plus de 60 jours

ENTETES = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept-Language": "fr-FR,fr;q=0.9",
}

# Évite les erreurs d'accents dans la console Windows
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


# --------------------------------------------------------------------------
#  Outils
# --------------------------------------------------------------------------

@dataclass
class Annonce:
    site: str
    id: str
    url: str
    prix: int | None = None
    surface: float | None = None
    pieces: int | None = None
    ville: str = ""
    type: str = ""  # "appartement" ou "maison"

    @property
    def cle(self) -> str:
        return f"{self.site}:{self.id}"


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def normaliser(texte: str) -> str:
    """'Saint-Étienne' -> 'saint-etienne'"""
    t = unicodedata.normalize("NFKD", texte).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")


def nombre(texte: str) -> float | None:
    """Extrait le premier nombre d'un texte : '1 533 €' -> 1533, '38,19 m²' -> 38.19"""
    m = re.search(r"\d[\d\s. \xa0]*(?:,\d+)?", texte or "")
    if not m:
        return None
    brut = re.sub(r"[\s. \xa0]", "", m.group()).replace(",", ".")
    try:
        return float(brut)
    except ValueError:
        return None


def decimal(texte: str) -> float | None:
    """'38,19' ou '75.94' -> 38.19 / 75.94 (pour les surfaces)"""
    try:
        return float(texte.replace(",", ".").strip())
    except (ValueError, AttributeError):
        return None


def get(url: str, navigateur: bool = False, **kw):
    """Requête HTTP. navigateur=True imite Chrome (nécessaire pour Orpi)."""
    if navigateur:
        r = cffi_requests.get(url, impersonate="chrome", timeout=30, **kw)
    else:
        r = requests.get(url, headers=ENTETES, timeout=30, **kw)
    r.raise_for_status()
    return r


_cache_villes: dict[str, dict] = {}


def infos_ville(nom: str) -> dict:
    """Trouve la zone Bien'ici, le code postal, etc. d'une ville."""
    if nom not in _cache_villes:
        r = get("https://res.bienici.com/suggest.json?q=" + urllib.parse.quote(nom))
        tous = r.json()
        resultats = ([x for x in tous if normaliser(x.get("name", "")) == normaliser(nom)]
                     or [x for x in tous if x.get("type") == "city"] or tous)
        if not resultats:
            raise ValueError(f"Ville introuvable : {nom}")
        _cache_villes[nom] = resultats[0]
    return _cache_villes[nom]


# Régions : on peut écrire "Île-de-France" dans config.yaml au lieu d'une ville
REGIONS = {
    "ile-de-france": [
        ("Paris", "75"), ("Seine-et-Marne", "77"), ("Yvelines", "78"), ("Essonne", "91"),
        ("Hauts-de-Seine", "92"), ("Seine-Saint-Denis", "93"), ("Val-de-Marne", "94"),
        ("Val-d'Oise", "95"),
    ],
}


def departements(zone: str) -> list[tuple[str, str]] | None:
    """Liste (nom, code) des départements si la zone est une région, sinon None."""
    return REGIONS.get(normaliser(zone))


# --------------------------------------------------------------------------
#  Sites
# --------------------------------------------------------------------------

def site_bienici(ville: str, cfg: dict) -> list[Annonce]:
    noms = [nom for nom, _ in departements(ville) or [(ville, "")]]
    zone = [z for nom in noms for z in infos_ville(nom)["zoneIds"]]
    types = {"appartement": "flat", "maison": "house"}
    filtres = {
        "size": 50, "from": 0, "filterType": "rent",
        "propertyType": [types[t] for t in cfg["types"]],
        "sortBy": "publicationDate", "sortOrder": "desc",
        "onTheMarket": [True],
        "zoneIdsByTypes": {"zoneIds": zone},
    }
    if cfg.get("loyer_max"):
        filtres["maxPrice"] = cfg["loyer_max"]
    if cfg.get("surface_min"):
        filtres["minArea"] = cfg["surface_min"]
    if cfg.get("surface_max"):
        filtres["maxArea"] = cfg["surface_max"]
    url = "https://www.bienici.com/realEstateAds.json?filters=" + urllib.parse.quote(json.dumps(filtres))
    annonces = []
    for a in get(url).json().get("realEstateAds", []):
        annonces.append(Annonce(
            site="Bien'ici", id=a["id"],
            url=f"https://www.bienici.com/annonce/{a['id']}",
            prix=a.get("price"), surface=a.get("surfaceArea"),
            pieces=a.get("roomsQuantity"),
            ville=f"{a.get('city', '')} ({a.get('postalCode', '')})",
            type="maison" if a.get("propertyType") == "house" else "appartement",
        ))
    return annonces


def site_pap(ville: str, cfg: dict) -> list[Annonce]:
    lieux = get("https://www.pap.fr/json/ac-geo?q=" + urllib.parse.quote(ville)).json()
    if not lieux:
        raise ValueError(f"Ville introuvable sur PAP : {ville}")
    code = lieux[0]["id"]
    # Filtres dans l'adresse PAP, ex. "-jusqu-a-700-euros-entre-25-et-40-m2"
    filtres = ""
    if cfg.get("loyer_max"):
        filtres += f"-jusqu-a-{cfg['loyer_max']}-euros"
    smin, smax = cfg.get("surface_min"), cfg.get("surface_max")
    if smin and smax:
        filtres += f"-entre-{smin}-et-{smax}-m2"
    elif smin:
        filtres += f"-a-partir-de-{smin}-m2"
    elif smax:
        filtres += f"-jusqu-a-{smax}-m2"
    annonces = []
    for type_ in cfg["types"]:
        time.sleep(2)  # PAP bloque les requêtes trop rapprochées
        page = get(f"https://www.pap.fr/annonce/locations-{type_}-g{code}{filtres}")
        soupe = BeautifulSoup(page.text, "html.parser")
        for carte in soupe.select(".search-list-item-alt, .search-list-item"):
            lien = carte.select_one("a.item-thumb-link[href*='/annonces/']")
            if not lien:
                continue  # encart publicitaire
            m = re.search(r"-r(\d+)", lien["href"])
            if not m:
                continue
            tags = carte.select_one(".item-tags")
            tags = tags.get_text(" ", strip=True) if tags else ""
            prix = carte.select_one(".item-price")
            img = carte.select_one("img[alt]")
            pieces = re.search(r"(\d+)\s*pi[eè]ce", tags)
            surface = re.search(r"([\d,.]+)\s*m²", tags)
            annonces.append(Annonce(
                site="PAP", id=m.group(1),
                url="https://www.pap.fr" + lien["href"],
                prix=int(nombre(prix.get_text())) if prix and nombre(prix.get_text()) else None,
                surface=decimal(surface.group(1)) if surface else None,
                pieces=int(pieces.group(1)) if pieces else (1 if "studio" in tags.lower() else None),
                ville=img["alt"] if img else ville,
                type=type_,
            ))
    return annonces


def site_orpi(ville: str, cfg: dict) -> list[Annonce]:
    url = ("https://www.orpi.com/recherche/rent?locations%5B0%5D%5Bvalue%5D="
           + normaliser(ville) + "&sort=date-down")
    for cle, param in [("loyer_max", "maxPrice"), ("surface_min", "minSurface"), ("surface_max", "maxSurface")]:
        if cfg.get(cle):
            url += f"&{param}={cfg[cle]}"
    page = get(url, navigateur=True).text
    m = re.search(r'data-result="([^"]*)"', page)
    if not m:
        raise ValueError("Format de page Orpi inattendu (le site a peut-être changé)")
    donnees = json.loads(html.unescape(m.group(1)))
    annonces = []
    for a in donnees.get("items", []):
        if a.get("transaction") != "rent" or a.get("sold"):
            continue
        annonces.append(Annonce(
            site="Orpi", id=str(a["id"]),
            url=f"https://www.orpi.com/annonce-location-{a['slug']}/",
            prix=a.get("price"), surface=a.get("surface"), pieces=a.get("nbRooms"),
            ville=(a.get("city") or {}).get("name", ""),
            type=a.get("type", ""),
        ))
    return annonces


def site_inli(ville: str, cfg: dict) -> list[Annonce]:
    region = departements(ville)
    if region:
        codes = [code for _, code in region]
    else:
        codes = [(infos_ville(ville).get("postalCodes") or [""])[0][:2]]
    ville_norm = normaliser(ville)
    liens = []
    for code in codes:
        page = get(f"https://www.inli.fr/locations/offres/x_d:{code}/")
        liens += BeautifulSoup(page.text, "html.parser").select("a[href^='/location-']")
    annonces = []
    for lien in liens:
        carte = lien.find_parent(class_="featured-item") or lien
        texte = carte.get_text(" | ", strip=True)
        # Inli n'a pas de recherche par ville : on garde celles du bon département
        # dont la ville correspond (ex. "Paris 20ème" pour "Paris")
        if not region and ville_norm not in normaliser(texte) and ville_norm not in lien["href"]:
            continue
        prix = re.search(r"([\d\s \xa0]+)\s*€", texte)
        surface = re.search(r"([\d.,]+)\s*m²", texte)
        pieces = re.search(r"(\d+)\s*pi[eè]ce", texte)
        type_ = "maison" if "/location-maison" in lien["href"] else "appartement"
        lieu = re.search(r"location-[a-z]+-(.+?)/", lien["href"])
        annonces.append(Annonce(
            site="Inli", id=lien["href"].rstrip("/").split("/")[-1],
            url="https://www.inli.fr" + lien["href"],
            prix=int(nombre(prix.group(1))) if prix else None,
            surface=decimal(surface.group(1)) if surface else None,
            pieces=int(pieces.group(1)) if pieces else (1 if "studio" in texte.lower() else None),
            ville=lieu.group(1).replace("-", " ").title() if lieu else ville,
            type=type_,
        ))
    return annonces


# --------------------------------------------------------------------------
#  SeLoger, via les emails d'alerte reçus sur Gmail (lecture seule)
# --------------------------------------------------------------------------

def _lien_annonce(url: str) -> str:
    """Suit les liens de suivi de l'email jusqu'à l'adresse de l'annonce,
    sans jamais interroger le site SeLoger lui-même."""
    for _ in range(5):
        hote = urllib.parse.urlparse(url).netloc
        if "seloger.com" in hote:
            return url
        try:
            r = requests.get(url, headers=ENTETES, timeout=15, allow_redirects=False)
        except requests.RequestException:
            return url
        suivant = r.headers.get("location")
        if not suivant:
            return url
        url = urllib.parse.urljoin(url, suivant)
    return url


def annonces_depuis_email(contenu_html: str) -> list[Annonce]:
    """Extrait les annonces d'un email d'alerte SeLoger."""
    soupe = BeautifulSoup(contenu_html, "html.parser")
    trouvees: dict[str, Annonce] = {}
    deja_vu_bloc = set()
    for lien in soupe.find_all("a", href=True):
        if not lien["href"].startswith("http"):
            continue
        # On remonte jusqu'au bloc de l'annonce : celui qui contient un prix
        bloc = lien
        for _ in range(8):
            texte = bloc.get_text(" ", strip=True)
            if "€" in texte:
                break
            bloc = bloc.parent
            if bloc is None:
                break
        # Un bloc d'annonce contient un seul prix ; sinon on est remonté trop haut
        if bloc is None or texte.count("€") != 1 or len(texte) > 600:
            continue
        if id(bloc) in deja_vu_bloc:
            continue  # plusieurs liens (photo, titre) pour la même annonce
        deja_vu_bloc.add(id(bloc))
        prix = re.search(r"(\d[\d\s \xa0.]*)\s*€", texte)
        surface = re.search(r"(\d+(?:[.,]\d+)?)\s*m²", texte)
        pieces = re.search(r"(\d+)\s*p(?:i[eè]ces?|\.)", texte)
        lieu = re.search(r"([A-ZÀ-Ÿ][\w'\- ]+?)\s*\(?(\d{5})\)?", texte)
        if not (prix and (surface or pieces)):
            continue  # pas une annonce (bandeau publicitaire, etc.)
        url = _lien_annonce(lien["href"])
        m = re.search(r"/(\d{6,})\.htm", url)
        ident = m.group(1) if m else normaliser(texte)[:80]
        trouvees[ident] = Annonce(
            site="SeLoger", id=ident, url=url,
            prix=int(nombre(prix.group(1))) if nombre(prix.group(1)) else None,
            surface=decimal(surface.group(1)) if surface else None,
            pieces=int(pieces.group(1)) if pieces else None,
            ville=f"{lieu.group(1).strip()} ({lieu.group(2)})" if lieu else "",
        )
    return list(trouvees.values())


def site_seloger_email(ville: str, cfg: dict) -> list[Annonce]:
    import email
    import imaplib

    adresse = os.environ.get("GMAIL_ADRESSE")
    mot_de_passe = (os.environ.get("GMAIL_MOT_DE_PASSE") or "").replace(" ", "")
    if not adresse or not mot_de_passe:
        raise ValueError("GMAIL_ADRESSE ou GMAIL_MOT_DE_PASSE manquant (voir README)")
    boite = imaplib.IMAP4_SSL("imap.gmail.com")
    try:
        boite.login(adresse, mot_de_passe)
        boite.select("INBOX", readonly=True)  # lecture seule : rien n'est modifié
        _, ids = boite.search(None, "X-GM-RAW", '"from:seloger.com newer_than:2d"')
        annonces = []
        for num in ids[0].split():
            _, donnees = boite.fetch(num, "(BODY.PEEK[])")
            message = email.message_from_bytes(donnees[0][1])
            for partie in message.walk():
                if partie.get_content_type() == "text/html":
                    contenu = partie.get_payload(decode=True).decode(
                        partie.get_content_charset() or "utf-8", errors="replace")
                    annonces += annonces_depuis_email(contenu)
        return annonces
    finally:
        try:
            boite.logout()
        except Exception:
            pass


SITES = {"bienici": site_bienici, "pap": site_pap, "orpi": site_orpi, "inli": site_inli,
         "seloger_email": site_seloger_email}
SITES_SANS_ZONE = {"seloger_email"}  # la zone est déjà réglée dans l'alerte SeLoger


# --------------------------------------------------------------------------
#  Filtres, mémoire et Telegram
# --------------------------------------------------------------------------

def correspond(a: Annonce, cfg: dict) -> bool:
    """Vérifie les critères. Une info manquante ne fait pas rejeter l'annonce."""
    if cfg.get("loyer_max") and a.prix and a.prix > cfg["loyer_max"]:
        return False
    if cfg.get("surface_min") and a.surface and a.surface < cfg["surface_min"]:
        return False
    if cfg.get("surface_max") and a.surface and a.surface > cfg["surface_max"]:
        return False
    if cfg.get("pieces_min") and a.pieces and a.pieces < cfg["pieces_min"]:
        return False
    if a.type and a.type not in cfg["types"]:
        return False
    return True


def charger_vues() -> dict:
    if FICHIER_VUES.exists():
        return json.loads(FICHIER_VUES.read_text(encoding="utf-8"))
    return {}


def sauver_vues(vues: dict) -> None:
    limite = (datetime.now(timezone.utc) - timedelta(days=JOURS_CONSERVATION)).isoformat()
    vues = {k: v for k, v in vues.items() if v >= limite}
    FICHIER_VUES.write_text(json.dumps(vues, indent=0, sort_keys=True), encoding="utf-8")


def telegram(texte: str) -> None:
    token, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        log("(Telegram non configuré, message affiché ici)\n" + texte)
        return
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat, "text": texte, "parse_mode": "HTML"},
        timeout=30,
    )
    if r.status_code == 429:  # trop de messages d'un coup : on patiente
        time.sleep(r.json().get("parameters", {}).get("retry_after", 5) + 1)
        return telegram(texte)
    if not r.ok:
        log(f"Erreur Telegram {r.status_code} : {r.text}")
    time.sleep(1)


def message(a: Annonce) -> str:
    details = []
    if a.prix:
        details.append(f"💶 {round(a.prix):,} €".replace(",", " "))
    if a.surface:
        details.append(f"📐 {a.surface:g} m²")
    if a.pieces:
        details.append(f"🚪 {a.pieces} pièce{'s' if a.pieces > 1 else ''}")
    return (
        f"🏠 <b>Nouveau logement · {html.escape(a.site, quote=False)}</b>\n"
        f"{' · '.join(details)}\n"
        f"📍 {' · '.join(x for x in [html.escape(a.ville, quote=False), a.type.capitalize()] if x)}\n"
        f'<a href="{html.escape(a.url)}">👉 Voir l\'annonce</a>'
    )


# --------------------------------------------------------------------------
#  Programme principal
# --------------------------------------------------------------------------

def verifier() -> None:
    cfg = yaml.safe_load(FICHIER_CONFIG.read_text(encoding="utf-8"))
    vues = charger_vues()
    maintenant = datetime.now(timezone.utc).isoformat()
    nouvelles: list[Annonce] = []

    for nom_site in cfg["sites"]:
        fonction = SITES.get(nom_site)
        if not fonction:
            log(f"Site inconnu dans config.yaml : {nom_site}")
            continue
        for ville in (cfg["villes"][:1] if nom_site in SITES_SANS_ZONE else cfg["villes"]):
            try:
                annonces = [a for a in fonction(ville, cfg) if correspond(a, cfg)]
            except Exception as e:
                log(f"⚠️  {nom_site} / {ville} : erreur ({e})")
                continue
            # Première fois qu'on interroge ce site pour cette ville :
            # on mémorise l'existant sans alerter, sinon vous recevriez des dizaines de messages.
            marqueur = f"_init:{nom_site}:{normaliser(ville)}"
            premiere_fois = marqueur not in vues
            n = 0
            for a in annonces:
                if a.cle not in vues:
                    vues[a.cle] = maintenant
                    if not premiere_fois:
                        nouvelles.append(a)
                        n += 1
            vues[marqueur] = maintenant
            etat = "première visite, annonces existantes mémorisées" if premiere_fois else f"{n} nouvelle(s)"
            log(f"{nom_site} / {ville} : {len(annonces)} annonce(s) correspondantes, {etat}")

    for a in nouvelles:
        telegram(message(a))
    sauver_vues(vues)
    log(f"Terminé : {len(nouvelles)} alerte(s) envoyée(s).")


def charger_env() -> None:
    """Lit un fichier .env local (TELEGRAM_TOKEN=..., TELEGRAM_CHAT_ID=...)."""
    f = DOSSIER / ".env"
    if f.exists():
        for ligne in f.read_text(encoding="utf-8").splitlines():
            if "=" in ligne and not ligne.strip().startswith("#"):
                k, v = ligne.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"'))


def afficher_chat_id() -> None:
    token = os.environ.get("TELEGRAM_TOKEN")
    if not token:
        sys.exit("Ajoutez d'abord TELEGRAM_TOKEN dans le fichier .env")
    maj = requests.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=30).json()
    chats = {u["message"]["chat"]["id"]: u["message"]["chat"].get("first_name", "")
             for u in maj.get("result", []) if "message" in u}
    if not chats:
        print("Aucun message reçu. Envoyez « bonjour » à votre bot sur Telegram puis relancez.")
    for cid, nom in chats.items():
        print(f"TELEGRAM_CHAT_ID={cid}   ({nom})")


if __name__ == "__main__":
    charger_env()
    p = argparse.ArgumentParser(description="Bot d'alerte logement")
    p.add_argument("--boucle", type=int, metavar="SECONDES", help="vérifier en continu")
    p.add_argument("--chat-id", action="store_true", help="afficher votre identifiant Telegram")
    p.add_argument("--test-telegram", action="store_true", help="envoyer un message de test")
    args = p.parse_args()

    if args.chat_id:
        afficher_chat_id()
    elif args.test_telegram:
        telegram("✅ Le bot logement est bien connecté !")
    elif args.boucle:
        while True:
            try:
                verifier()
            except Exception as e:
                log(f"Erreur : {e}")
            time.sleep(args.boucle)
    else:
        verifier()
