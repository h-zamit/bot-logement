# Bot d'alerte logement

Surveille **Bien'ici, PAP, Orpi et Inli** et vous envoie un message Telegram dès qu'une
nouvelle annonce de location correspond à vos critères.

> SeLoger n'est pas pris en charge : le site bloque les robots. Bien'ici reprend
> une grande partie des annonces d'agences, donc vous en verrez beaucoup quand même.

## 1. Choisir ses critères

Ouvrez `config.yaml` et modifiez la zone, le loyer maximum, la surface minimum et maximum,
le nombre de pièces et les types de logement. La zone peut être une ville (« Paris »)
ou toute la région « Île-de-France » (les 8 départements : 75, 77, 78, 91, 92, 93, 94, 95).

## 2. Créer le bot Telegram (5 minutes)

1. Dans Telegram, ouvrez une conversation avec **@BotFather** et envoyez `/newbot`.
2. Choisissez un nom, puis un identifiant finissant par `bot` (ex. `alerte_logement_hamza_bot`).
3. BotFather vous donne un **token** du type `123456789:AAH...`. Gardez-le secret.
4. Ouvrez la conversation avec votre nouveau bot et envoyez-lui « bonjour ».
5. Dans le dossier du projet, créez un fichier `.env` contenant :
   ```
   TELEGRAM_TOKEN=123456789:AAH...
   ```
6. Lancez `python bot.py --chat-id` : il affiche une ligne `TELEGRAM_CHAT_ID=...`.
   Ajoutez-la dans `.env`.
7. Vérifiez avec `python bot.py --test-telegram` : vous devez recevoir un message.

## 3. Lancer le bot

**Sur votre PC** (fonctionne tant que le PC est allumé) :
```
pip install -r requirements.txt
python bot.py --boucle 300
```

**Sur GitHub Actions** (gratuit, 24h/24) :
1. Créez un dépôt **public** sur GitHub et envoyez-y ce dossier
   (le fichier `.env` n'est jamais envoyé).
   Le dépôt doit être public : un dépôt privé ne dispose que de 2000 minutes
   gratuites par mois, et une vérification toutes les 5 minutes en demande bien plus.
   Vos identifiants Telegram restent secrets, mais vos critères (`config.yaml`) seront visibles.
2. Dans le dépôt : **Settings → Secrets and variables → Actions → New repository secret**,
   ajoutez `TELEGRAM_TOKEN` et `TELEGRAM_CHAT_ID`.
3. Onglet **Actions → Bot logement → Run workflow** pour un premier lancement.
   Ensuite il tourne seul toutes les 5 à 15 minutes environ.

## 4. Ajouter SeLoger (via vos emails d'alerte)

SeLoger bloque les robots : le bot lit donc les **emails d'alerte** que SeLoger vous envoie,
en lecture seule (il ne marque rien comme lu et ne supprime rien).

1. Sur SeLoger, créez une alerte (location, zone, budget, surface) et choisissez
   de la recevoir **par email**, sur votre adresse Gmail.
2. Activez la validation en deux étapes de votre compte Google :
   https://myaccount.google.com/signinoptions/twosv
3. Créez un **mot de passe d'application** : https://myaccount.google.com/apppasswords
   (nom : « bot logement »). Google affiche 16 lettres : copiez-les.
4. Ajoutez dans `.env` :
   ```
   GMAIL_ADRESSE=votre.adresse@gmail.com
   GMAIL_MOT_DE_PASSE=abcd efgh ijkl mnop
   ```
5. Sur GitHub, ajoutez les mêmes valeurs en secrets `GMAIL_ADRESSE` et `GMAIL_MOT_DE_PASSE`.

Ce mot de passe ne sert qu'au bot ; vous pouvez le supprimer à tout moment sur la même page Google.

## Fonctionnement

- Au premier passage, le bot mémorise les annonces existantes **sans vous alerter**
  (sinon vous recevriez des dizaines de messages). Seules les suivantes déclenchent une alerte.
- Les annonces déjà envoyées sont enregistrées dans `annonces_vues.json`.
- Si un site change sa page ou bloque le bot, une ligne `⚠️ erreur` apparaît
  dans le journal et les autres sites continuent de fonctionner.
