"""Which language to write in.

The concierge talks to a traveller in the traveller's language, and writes to
an operator in English plus the operator's own language, as our outreach does.
The fixed lines around what the model writes live here, per language.
"""

# The language of an operator's country, where it is not English. Countries
# with several languages (Belgium, Switzerland, Luxembourg) get English only.
COUNTRY_LANGUAGE = {
    **dict.fromkeys([
        "mexico", "guatemala", "honduras", "elsalvador", "nicaragua", "costarica", "panama",
        "cuba", "dominicanrepublic", "puertorico", "argentina", "bolivia", "chile",
        "colombia", "ecuador", "paraguay", "peru", "uruguay", "venezuela", "spain", "andorra",
    ], "es"),
    **dict.fromkeys(["brazil", "portugal"], "pt"),
    **dict.fromkeys(["france", "monaco", "guadeloupe", "martinique", "haiti", "frenchguiana",
                     "saintbartholomy", "saintmartin"], "fr"),
    **dict.fromkeys(["suriname", "netherlands", "aruba", "netherlandsantilles"], "nl"),
    **dict.fromkeys(["germany", "austria", "liechtenstein"], "de"),
    **dict.fromkeys(["italy", "sanmarino", "vaticancity"], "it"),
}

NAMES = {"en": "English", "es": "Spanish", "pt": "Portuguese", "fr": "French",
         "nl": "Dutch", "de": "German", "it": "Italian"}


def of_page(path):
    """The local language of the country a page is in, or "en"."""
    parts = str(path or "").strip("/").split("/")
    return COUNTRY_LANGUAGE.get(parts[1], "en") if len(parts) > 1 else "en"


# What the operator reads around the enquiry, in each language.
OPERATOR = {
    "en": {
        "hello": "Hello {title},",
        "intro": "{name} found you on World66 and asked us to pass this on:",
        "reply": ("You can reply to this mail and it goes straight to them, not to us. What "
                  "they need back is whether you can take it, when, and what it costs."),
        "about": ("Sent by the World66 concierge on behalf of {name} <{email}>. World66 is a "
                  "free travel guide. Your listing on it is editorial: you are not paying for "
                  "it, and we take no commission on anything you arrange."),
        "same": "The same message in English",
    },
    "es": {
        "hello": "Hola, {title}:",
        "intro": "{name} les encontró en World66 y nos pidió que les hiciéramos llegar esto:",
        "reply": ("Pueden responder a este correo y la respuesta le llega directamente a "
                  "{name}, no a nosotros. Lo que necesita saber es si pueden hacerlo, cuándo y "
                  "cuánto cuesta."),
        "about": ("Enviado por el concierge de World66 en nombre de {name} <{email}>. World66 "
                  "es una guía de viajes gratuita. Su ficha es editorial: no pagan por ella y no "
                  "cobramos comisión por nada de lo que acuerden."),
        "same": "El mismo mensaje en español",
    },
    "pt": {
        "hello": "Olá, {title},",
        "intro": "{name} encontrou vocês no World66 e nos pediu para encaminhar esta mensagem:",
        "reply": ("Vocês podem responder a este e-mail e a resposta vai direto para {name}, não "
                  "para nós. O que precisa saber é se vocês podem fazer, quando e quanto custa."),
        "about": ("Enviado pelo concierge do World66 em nome de {name} <{email}>. O World66 é "
                  "um guia de viagem gratuito. A página de vocês é editorial: vocês não pagam "
                  "por ela, e não cobramos comissão sobre nada que combinem."),
        "same": "A mesma mensagem em português",
    },
    "fr": {
        "hello": "Bonjour {title},",
        "intro": "{name} vous a trouvé sur World66 et nous a demandé de vous transmettre ceci :",
        "reply": ("Vous pouvez répondre à ce mail : la réponse va directement à {name}, pas à "
                  "nous. Il lui faut savoir si c'est possible, quand, et à quel prix."),
        "about": ("Envoyé par le concierge de World66 au nom de {name} <{email}>. World66 est "
                  "un guide de voyage gratuit. Votre fiche est éditoriale : vous ne la payez "
                  "pas, et nous ne prenons aucune commission sur ce que vous conviendrez."),
        "same": "Le même message en français",
    },
    "nl": {
        "hello": "Hallo {title},",
        "intro": "{name} vond u op World66 en vroeg ons dit door te sturen:",
        "reply": ("U kunt op deze mail antwoorden; het antwoord gaat rechtstreeks naar {name}, "
                  "niet naar ons. Wat {name} wil weten is of het kan, wanneer, en wat het kost."),
        "about": ("Verstuurd door de World66-concierge namens {name} <{email}>. World66 is een "
                  "gratis reisgids. Uw vermelding is redactioneel: u betaalt er niet voor en wij "
                  "vragen geen commissie op wat u afspreekt."),
        "same": "Hetzelfde bericht in het Nederlands",
    },
    "de": {
        "hello": "Hallo {title},",
        "intro": "{name} hat Sie auf World66 gefunden und uns gebeten, Ihnen dies weiterzuleiten:",
        "reply": ("Sie können auf diese Mail antworten; die Antwort geht direkt an {name}, nicht "
                  "an uns. {name} möchte wissen, ob es möglich ist, wann und was es kostet."),
        "about": ("Gesendet vom World66-Concierge im Namen von {name} <{email}>. World66 ist "
                  "ein kostenloser Reiseführer. Ihr Eintrag ist redaktionell: Sie zahlen nichts "
                  "dafür, und wir nehmen keine Provision auf das, was Sie vereinbaren."),
        "same": "Dieselbe Nachricht auf Deutsch",
    },
    "it": {
        "hello": "Buongiorno {title},",
        "intro": "{name} vi ha trovato su World66 e ci ha chiesto di inoltrarvi questo messaggio:",
        "reply": ("Potete rispondere a questa mail: la risposta va direttamente a {name}, non a "
                  "noi. Ha bisogno di sapere se è possibile, quando e quanto costa."),
        "about": ("Inviato dal concierge di World66 per conto di {name} <{email}>. World66 è "
                  "una guida di viaggio gratuita. La vostra scheda è editoriale: non la pagate, "
                  "e non prendiamo commissioni su ciò che concorderete."),
        "same": "Lo stesso messaggio in italiano",
    },
}

# What the traveller reads around the concierge's own words, by mail.
TRAVELLER = {
    "en": {
        "enquiry": "The enquiry, to {names}:",
        "approve": ("If it is right, press the button or reply with \"send\", and it goes to "
                    "them with your address to reply to. Nothing is sent until you do. This "
                    "stays open for a day."),
        "sent": ("Sent to {names}. They reply to you directly at this address; small operators "
                 "can take a few days."),
        "failed": "It could not be sent to {names}.",
        "retry": "It could not be sent just now. Reply with \"send\" again in a while.",
        "already": "That enquiry has already gone out.",
        "closed": ("That enquiry is no longer open: it was sent already, or more than a day has "
                   "passed. Ask me to write it again."),
        "disclosure": ("I'm an AI assistant for World66. I find operators in the guide's own free "
                       "pages, with no paid placement and no commission, and pass your enquiry "
                       "on so they can reply to you directly."),
    },
    "nl": {
        "enquiry": "De aanvraag, aan {names}:",
        "approve": ("Klopt het? Druk op de knop of antwoord met \"verstuur\", dan gaat hij naar "
                    "hen, met jouw adres om op te antwoorden. Er gaat niets weg tot je dat doet. "
                    "Dit blijft een dag open."),
        "sent": ("Verstuurd naar {names}. Ze antwoorden je rechtstreeks op dit adres; kleine "
                 "aanbieders doen daar soms een paar dagen over."),
        "failed": "Naar {names} kon hij niet worden verstuurd.",
        "retry": "Versturen lukte nu niet. Antwoord over een tijdje nog eens met \"verstuur\".",
        "already": "Die aanvraag is al verstuurd.",
        "closed": ("Die aanvraag staat niet meer open: hij is al verstuurd, of er is meer dan een "
                   "dag voorbij. Vraag me hem opnieuw te schrijven."),
        "disclosure": ("Ik ben een AI-assistent van World66. Ik zoek aanbieders op de gratis "
                       "pagina's van de gids, zonder betaalde plaatsing en zonder commissie, en "
                       "stuur je aanvraag door zodat ze je rechtstreeks antwoorden."),
    },
    "es": {
        "enquiry": "La consulta, para {names}:",
        "approve": ("Si está bien, pulsa el botón o responde \"enviar\" y se la mandamos, con tu "
                    "dirección para que te contesten. No se envía nada hasta entonces. Queda "
                    "abierta un día."),
        "sent": ("Enviada a {names}. Te responderán directamente a esta dirección; los "
                 "operadores pequeños pueden tardar unos días."),
        "failed": "No se pudo enviar a {names}.",
        "retry": "No se pudo enviar ahora. Vuelve a responder \"enviar\" dentro de un rato.",
        "already": "Esa consulta ya se envió.",
        "closed": ("Esa consulta ya no está abierta: ya se envió o ha pasado más de un día. "
                   "Pídeme que la escriba de nuevo."),
        "disclosure": ("Soy un asistente de IA de World66. Busco operadores en las páginas "
                       "gratuitas de la guía, sin publicidad pagada ni comisiones, y les paso tu "
                       "consulta para que te respondan directamente."),
    },
    "fr": {
        "enquiry": "La demande, pour {names} :",
        "approve": ("Si elle vous convient, appuyez sur le bouton ou répondez « envoyer », et elle "
                    "leur est transmise avec votre adresse pour vous répondre. Rien ne part avant. "
                    "Elle reste ouverte un jour."),
        "sent": ("Envoyée à {names}. Ils vous répondent directement à cette adresse ; les petits "
                 "opérateurs mettent parfois quelques jours."),
        "failed": "Elle n'a pas pu être envoyée à {names}.",
        "retry": "L'envoi n'a pas abouti. Répondez de nouveau « envoyer » un peu plus tard.",
        "already": "Cette demande est déjà partie.",
        "closed": ("Cette demande n'est plus ouverte : elle est déjà partie, ou plus d'un jour "
                   "s'est écoulé. Demandez-moi de la réécrire."),
        "disclosure": ("Je suis un assistant IA de World66. Je trouve des opérateurs dans les "
                       "pages gratuites du guide, sans placement payant ni commission, et je leur "
                       "transmets votre demande pour qu'ils vous répondent directement."),
    },
    "de": {
        "enquiry": "Die Anfrage, an {names}:",
        "approve": ("Wenn sie stimmt, drücken Sie den Knopf oder antworten Sie mit \"senden\"; "
                    "dann geht sie mit Ihrer Adresse für die Antwort hinaus. Vorher wird nichts "
                    "gesendet. Das bleibt einen Tag offen."),
        "sent": ("An {names} gesendet. Sie antworten Ihnen direkt an diese Adresse; kleine "
                 "Anbieter brauchen manchmal ein paar Tage."),
        "failed": "An {names} konnte sie nicht gesendet werden.",
        "retry": "Das Senden hat gerade nicht geklappt. Antworten Sie später noch einmal mit \"senden\".",
        "already": "Diese Anfrage ist schon hinausgegangen.",
        "closed": ("Diese Anfrage ist nicht mehr offen: Sie wurde schon gesendet, oder es ist "
                   "mehr als ein Tag vergangen. Bitten Sie mich, sie neu zu schreiben."),
        "disclosure": ("Ich bin ein KI-Assistent von World66. Ich finde Anbieter auf den "
                       "kostenlosen Seiten des Reiseführers, ohne bezahlte Platzierung und ohne "
                       "Provision, und leite Ihre Anfrage weiter, damit sie Ihnen direkt antworten."),
    },
}


def operator_text(lang):
    return OPERATOR.get(lang, OPERATOR["en"])


def traveller_text(lang):
    return TRAVELLER.get(lang, TRAVELLER["en"])
