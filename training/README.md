# Modèle de lecture spécialisé (en préparation)

But : remplacer le grand modèle de vision (qwen2.5vl:7b, carte graphique nécessaire) par un **petit modèle
qui ne sait lire que des adresses belges sur des lettres** (10 à 60 Mo), assez léger pour tourner sur le téléphone.

## Principe

1. **Repérer les lignes** du bloc d'adresse (petit détecteur).
2. **Lire chaque ligne** (petit modèle de reconnaissance, réentraîné sur des adresses).
3. **Lire avec la liste en tête** : codes postaux belges et rues du tableau de tri. Une lecture hésitante ne
   peut sortir que sur une adresse qui existe.

## Données d'entraînement

| Source | Comment | Où |
|---|---|---|
| Enveloppes fabriquées | `py training/synth.py --count 50000` : adresses BeST réelles, polices manuscrites et imprimées, défauts de photo | `training/out/synth/` |
| Vraies lettres | Réglages du téléphone → « Garder les lettres lues sur mon PC ». Le grand modèle donne une première lecture, le tableau ou le facteur la confirme | `server/data/samples/` |

Les deux dossiers sont hors de Git : les vraies lettres contiennent des adresses de personnes réelles et ne quittent pas le PC.

Statut d'un exemple réel (`<id>.json`) : `lu` (non confirmé), `tableau` (trouvé dans le tableau à 90 % ou plus),
`facteur` (tournée confirmée à la main). Pour l'entraînement, on garde `tableau` et `facteur`.

Polices : celles de Windows sont utilisées. Pour plus de variété d'écriture, déposez des polices manuscrites
libres (.ttf) dans `training/fonts/`.

## Premier modèle (décembre 2026)

Entraîné sur 60 000 enveloppes fabriquées (RTX 5080, environ 40 minutes en tout) :

```
training/.venv/Scripts/python training/synth.py ...        # enveloppes (voir plus haut)
training/.venv/Scripts/python training/train_lines.py      # lecteur de lignes : CRNN, 2,3 M paramètres
training/.venv/Scripts/python training/train_detect.py     # repérage des lignes : 0,4 M paramètres
training/.venv/Scripts/python training/evaluate.py --split test-new-fonts --n 300 [--server URL --code CODE]
training/.venv/Scripts/python training/export.py           # → out/models/detect.onnx (1,7 Mo) + lines.onnx (9,3 Mo)
```

Environnement : `py -3.12 -m venv training/.venv`, puis `pip install torch --index-url https://download.pytorch.org/whl/cu128`
et `pip install pillow numpy onnx onnxruntime onnxscript`.

Mesure sur 300 lettres écrites avec des polices **jamais vues** à l'entraînement, adresse complète juste
(rue + numéro + code postal), comparée au grand modèle (qwen2.5vl:7b) sur les mêmes lettres :

| | Petit modèle | Grand modèle |
|---|---|---|
| Imprimé | 95,5 % | 96,4 % |
| Manuscrit (polices) | 93,1 % | 97,3 % |
| Temps par lettre | 30 ms sur 1 cœur de PC | 830 ms sur la carte graphique |
| Taille | 11 Mo | 6 Go |

Limite importante : ce sont des lettres fabriquées. Les polices « manuscrites » sont bien plus régulières
qu'une vraie écriture : le vrai score sur le manuscrit ne sera connu qu'avec des lettres réelles
(option « Garder les lettres lues sur mon PC »).

Avant le repérage, la photo est redressée (angle où l'encre forme les rangées les plus nettes) :
sans cela, deux lignes manuscrites inclinées se touchent et sont prises pour une seule.

## Étapes suivantes

- Réentraîner avec les vraies lettres collectées (statut `tableau` ou `facteur`) mélangées aux fabriquées.
- Mesurer contre le grand modèle sur ces lettres réelles.
- Intégrer les fichiers ONNX dans l'application (onnxruntime-web, lecture hors ligne), le serveur restant en secours.
