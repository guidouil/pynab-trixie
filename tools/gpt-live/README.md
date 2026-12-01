# GPT-Live sur le lapin

Le Raspberry Pi envoie le son du microphone à GPT-Live et diffuse la réponse
sur le haut-parleur du lapin. Le Mac et l’application Nabaztag IA peuvent être
éteints. Il faut un Pi Zero W sous Pynab Trixie avec sa carte TagTagTag et
un accès Internet. Le bouton, le signal d’écoute et l’animation native ont
été vérifiés sur le lapin de référence.

## Installer sur le Pi

Après avoir installé ou mis à jour la branche `trixie`, se connecter au Pi
en SSH avec le compte administrateur et installer le service facultatif.

```sh
sudo bash /opt/pynab/tools/gpt-live/install.sh
```

Le script installe les dépendances, le programme dans
`/usr/local/lib/pynab-gpt-live/` et les services systemd. Le Pi écoute les
événements du bouton dès son démarrage. Il ouvre le microphone et la
connexion GPT-Live à la demande, une fois la clé configurée. Relancer cette
commande après une mise à jour de Pynab qui modifie GPT-Live. Le script
conserve la clé déjà enregistrée.

## Configurer la clé et parler

Sur un compte ChatGPT Pro ou Business admissible, activer les crédits API
inclus et créer une clé de projet dans l’organisation API associée. Pour
rester dans le budget inclus, laisser cette organisation sans crédits achetés
ni recharge automatique. Chaque session décompte des crédits API selon sa
durée. [Activer les crédits et créer une clé](https://developers.openai.com/api/docs/guides/chatgpt-api-credits)

Pour configurer la clé, ouvrir un tunnel SSH depuis l’appareil sur lequel tu
utilises le Terrier. Remplacer `pi` par ton compte administrateur si besoin,
et `nom-du-lapin.local` par le nom ou l’adresse IP de ton lapin.

```sh
ssh -N -L 127.0.0.1:8123:127.0.0.1:80 pi@nom-du-lapin.local
```

Garder cette commande ouverte et accéder au [Terrier par le tunnel](http://127.0.0.1:8123/services/gpt-live/).
Le tunnel chiffre les échanges jusqu’au Pi. Utiliser cette adresse pour
saisir la clé et piloter le service.

1. Coller la clé dans **Clé API OpenAI** et cliquer sur **Enregistrer la clé**.
   Le Terrier la conserve sur le Pi dans `/etc/pynab/gpt-live.key`, réservé à
   `root`. La clé est chargée par systemd pour la durée de la session.
2. Faire un appui court sur le bouton quand le lapin est éveillé et au repos,
   ou cliquer sur **Démarrer la session** dans le Terrier. Attendre le signal
   d’écoute avant de parler. Seul le Pi assure la capture, la connexion à
   OpenAI et la lecture.
3. Faire un nouvel appui court ou cliquer sur **Arrêter la session**. La
   session reste ouverte jusque-là, sauf si OpenAI la ferme, si la connexion
   est coupée ou si le Pi s’arrête. Fermer le navigateur ou le tunnel laisse
   la session en cours. Les crédits sont décomptés pendant la session, y
   compris pendant les silences.

Les lumières et les oreilles jouent la chorégraphie native de Pynab pendant
les réponses vocales de GPT-Live.

## Personnaliser le lapin

Dans **Services → GPT-Live**, renseigner le prénom, le nom et le prompt
système dans **Personnalité et modèles**. Le prompt s’applique au modèle vocal et peut définir le ton,
la langue et la manière de répondre. Un prompt vide utilise la personnalité
par défaut du Nabaztag. Les réglages s’appliquent à l’ouverture de la prochaine
session.

Le modèle vocal gère l’écoute et la parole (`gpt-live-1.1` par défaut, ou
`gpt-live-1`). Le modèle de raisonnement traite les questions que le modèle
vocal lui délègue (`gpt-6-luna` par défaut, ou `gpt-6-sol`). Les deux modèles
ont besoin d’être accessibles dans le projet API utilisé. [Délégation GPT-Live](https://developers.openai.com/api/docs/guides/live-delegation)

Quitter Nabaztag IA sur le Mac avant d’utiliser le bouton avec GPT-Live.
L’application Mac écoute elle aussi l’appui court et peut essayer de
réserver le lapin en même temps.

Le diagnostic se consulte sur le Pi avec
`sudo journalctl -u nabgptlive-button.service -u nabgptlived.service -n 40 --no-pager`.

## Interroger le Terrier et suivre le lapin blanc

Pendant la session, demande par exemple « Le lecteur de badges est-il détecté ? »,
« La météo du Terrier est-elle active ? » ou « Quelle heure donne ton horloge ? ».
Le lapin consulte l’état de Pynab, l’état des services du Terrier ou l’heure du
Pi, puis te répond à voix haute. Le service météo indique ici s’il tourne.
Les fonctions sont en lecture seule. Les résultats résumés sont transmis au
modèle délégué pour qu’il puisse répondre. [Appels de fonctions GPT-Live](https://developers.openai.com/api/docs/guides/live-delegation)

Dis « Suis le lapin blanc » pour découvrir les pistes de la Matrice.
« Pilule rouge », « Pilule bleue » et « Appelle l’opérateur » marchent aussi
directement. Essaie « Il n’y a pas de cuillère » pour un dernier clin d’œil.

## Météo, qualité de l’air, actualités et recherche

Le lapin connaît la date locale du Pi dès l’ouverture de la conversation.
Pour l’heure exacte, il relit l’horloge du Pi à la demande.

- « Quel temps fera-t-il demain ? » ou « Météo à Lyon aujourd’hui et demain »
  consulte Météo-France. Sans ville dans la question, le lapin reprend le lieu
  configuré dans le Terrier.
- « Quelle est la qualité de l’air chez moi ? » reprend le lieu réglé dans la
  météo du Terrier et le type d’indice choisi dans le service Qualité de l’air.
  Le lapin donne une estimation de Copernicus CAMS via Open-Meteo.
  [Données de qualité de l’air](https://open-meteo.com/en/docs/air-quality-api)
- « Lis-moi les titres du jour » propose un titre par rubrique. « Les infos
  tech » ou « Le bulletin international » donne jusqu’à trois titres de la
  rubrique. Les flux proviennent de France 24 et du Monde.
- « Cherche sur le Web quand ouvre le musée de Normandie » lance une recherche
  via OpenAI. Le lapin résume les résultats et nomme les sources.
  [Recherche Web OpenAI](https://developers.openai.com/api/docs/guides/tools-web-search)

« Fais-moi le briefing du matin » combine la date, la météo du jour et deux
titres récents dans une seule réponse.

## Écouter la radio

Dis « Mets Radio Phénix » ou demande Nova, franceinfo, France Inter, FIP ou
France Culture. Après l’annonce, GPT-Live ferme la connexion OpenAI et le
microphone, puis le flux de la station prend le relais. Il reste actif au plus
une heure. Pour l’arrêter, fais un appui court ou clique sur **Arrêter la
session** dans le Terrier. Un nouvel appui démarre une nouvelle conversation.

## Désinstaller

Arrêter les services et supprimer leurs fichiers, la clé et le profil enregistrés.

```sh
sudo systemctl disable --now nabgptlive-button.service
sudo systemctl stop nabgptlived.service
sudo rm -f /etc/systemd/system/nabgptlive-button.service /etc/systemd/system/nabgptlived.service /etc/pynab/gpt-live.key /etc/pynab/gpt-live-profile.json
sudo rm -f /usr/local/lib/pynab-gpt-live/{button,gpt_live,pynab_tools,easter_eggs,local_forecast,headlines,live_radio}.py
sudo rmdir /usr/local/lib/pynab-gpt-live
sudo systemctl daemon-reload
```

Pour invalider définitivement la clé, la révoquer dans le projet où elle a été
créée. [Gestion des clés API](https://platform.openai.com/api-keys)
