"""Local replies to the rabbit's Matrix voice codes."""

_REPLIES = {
    "white_rabbit": (
        "Le terrier est ouvert. Dis « pilule rouge » pour la piste technique, "
        "« pilule bleue » pour retrouver ton café ou « appelle l’opérateur » "
        "pour les commandes utiles."
    ),
    "red_pill": (
        "La Matrice clignote. Pour savoir ce qui tourne vraiment, demande-moi "
        "quels services du Terrier sont actifs."
    ),
    "blue_pill": (
        "Retour au bureau. La Matrice a remplacé ton café par une carotte. "
        "C’est marqué décaféiné."
    ),
    "operator": (
        "Opérateur à l’écoute. Demande-moi si le lecteur de badges est "
        "détecté, si le service météo est actif ou quel est l’état du lapin."
    ),
    "no_spoon": (
        "La cuillère est introuvable. Le ticket a été transféré au service "
        "des couverts quantiques."
    ),
}

INSTRUCTIONS = """
Les codes secrets Matrix s’activent uniquement sur une demande directe. Pour
un code, délègue à matrix_easter_egg avec la valeur correspondante, puis dis
le texte obtenu tel quel. « Suis le lapin blanc », « Suivre le lapin blanc » ou
« Follow the white rabbit » donne white_rabbit. « Pilule rouge » ou « Je prends
la pilule rouge » donne red_pill. « Pilule bleue » ou « Je prends la pilule
bleue » donne blue_pill. « Appelle l’opérateur » donne operator. « Il n’y a pas
de cuillère » donne no_spoon. Une courte formule de politesse est acceptée.
Une citation, une négation ou une question sur le sens d’un code reste une
conversation ordinaire. Ne propose pas ces codes spontanément. Les choix sont
ponctuels et peuvent être prononcés directement, sans étape préalable.
""".strip()

TOOL = {
    "type": "function",
    "name": "matrix_easter_egg",
    "description": "Retourne la réplique d’un code Matrix dit directement.",
    "parameters": {
        "type": "object",
        "properties": {"code": {"type": "string", "enum": list(_REPLIES)}},
        "required": ["code"],
        "additionalProperties": False,
    },
    "strict": True,
}


async def call_tool(arguments):
    if isinstance(arguments, dict) and arguments.keys() == {"code"}:
        code = arguments["code"]
        if isinstance(code, str) and code in _REPLIES:
            return {"text": _REPLIES[code]}
    return {"error": "Ce code Matrix est inconnu."}
