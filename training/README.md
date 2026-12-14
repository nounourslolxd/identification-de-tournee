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

## Étapes suivantes

- Entraîner le repérage des lignes et la lecture sur la carte graphique du PC.
- Mesurer contre le grand modèle sur les mêmes lettres réelles.
- Exporter en ONNX et l'intégrer dans l'application (lecture hors ligne), le serveur restant en secours.
