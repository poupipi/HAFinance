# HAFinance — Gestionnaire Financier & Patrimonial Souverain

Application web/mobile (PWA) **100 % auto-hébergée** conçue pour tourner en **Add-on Home Assistant OS sur Raspberry Pi 5** (ARM64) et en local sur Windows/Linux.

Pensée pour centraliser en un seul endroit :
- **DKB (2 comptes courants)** via l'API officielle DSP2 **Enable Banking** (gratuit pour usage personnel, sans stocker tes mots de passe bancaires)
- **ING Direkt-Depot (ETF)** via import natif de tes PDF ING (*Wertpapierabrechnung / Sparplan / Ertragsabrechnung*) + mise à jour quotidienne automatique des cours par ISIN
- **ING Baufinanzierung (Crédit immobilier)** via un moteur d'amortissement exact (*Sollzins*, mensualité, *Sondertilgungen*)
- **Société Générale Compte-Titres (CTO)** via import CSV + valorisation boursière quotidienne automatique
- **Migration historique** via import CSV Finanzguru / DKB

---

## 1. Installation sur Raspberry Pi 5 (Home Assistant OS)

1. Pousse ce dépôt sur GitHub (`https://github.com/poupipi/HAFinance`).
2. Dans **Home Assistant** : **Paramètres → Modules complémentaires → Boutique de modules complémentaires → ⋮ (en haut à droite) → Dépôts**.
3. Ajoute l'URL : `https://github.com/poupipi/HAFinance` puis clique sur **Ajouter**.
4. Installe **HAFinance**, active **Afficher dans la barre latérale** (*Ingress*) et démarre l'add-on.
5. Toutes tes données (`/data/finance.db`, clé `.pem`, archives d'imports) sont stockées localement sur ton Pi et incluses automatiquement dans tes **sauvegardes Home Assistant**.

---

## 2. Configurer Enable Banking pour tes 2 comptes DKB (gratuit perso, 0 port ouvert)

1. Connecte-toi sur [enablebanking.com/cp/applications](https://enablebanking.com/cp/applications).
2. Clique sur **Add new application** :
   - **Environment** : `Production` (en mode restreint personnel gratuit)
   - **Name** : `HAFinance`
   - **Redirect URLs** : `https://localhost:8099/api/enablebanking/callback`
   - Clique sur **Generate new key** (ou importe ta propre clé publique RSA) et télécharge le fichier **clé privée `.pem`**.
   - Note l'**Application ID** (format UUID).
3. Dans **HAFinance → Synchro & Imports** :
   - Colle ton **Application ID** et la **Redirect URL**, puis clique sur **Enregistrer**.
   - Importe ton fichier **`.pem`** (il reste stocké uniquement dans `/data/keys/`).
   - Clique sur **Chercher banque** (`DE` + `DKB`), sélectionne **DKB** et clique sur **Connecter**.
   - Ouvre le lien d'autorisation, valide dans ta **DKB-App** (coche tes 2 comptes courants).
   - À la fin, le navigateur est redirigé vers `https://localhost:8099/api/enablebanking/callback?code=...` (même si la page affiche une erreur locale, l'URL dans la barre d'adresse contient `?code=...`).
   - Copie toute cette URL, colle-la dans HAFinance → **Finaliser la connexion & synchroniser**.
4. C'est tout ! HAFinance synchronise ensuite automatiquement tes 2 comptes DKB toutes les 12h et t'envoie une notification Home Assistant avant l'expiration du consentement (90–180 jours).

---

## 3. Lancer en local sur Windows (développement / test)

```powershell
cd C:\DEV\HAFinance\hafinance
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8099
```

Ouvre ensuite `http://localhost:8099` dans ton navigateur (un bouton **Charger données démo** te permet de tout explorer immédiatement).

### Lancer les tests automatisés

```powershell
cd C:\DEV\HAFinance\hafinance
pytest -v
```
