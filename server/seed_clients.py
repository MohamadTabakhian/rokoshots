"""The 20 clients currently hardcoded in clients.js, in page order.

This mirrors the `pool` / `names` / `photoCounts` / `logos` arrays at the
top of clients.js. It is a deliberate copy: clients.js is still the live
source for the public page, and this file only exists to seed the
database once. Once clients.html reads from /api/clients, the arrays in
clients.js go away and this module can go with them.
"""

POOL = [
    "star1.jpg", "star2.jpg", "star3.jpg", "star4.jpg",
    "habtoor1.JPG", "habtoor2.JPG", "habtoor3.JPG", "habtoor4.JPG",
    "velvet1.jpg", "velvet2.jpg", "velvet3.jpg", "velvet4.jpg",
    "avalon1.jpeg", "avalon2.jpeg", "avalon3.jpeg", "avalon4.jpeg",
    "gemini1.jpg", "gemini2.jpg", "gemini3.jpg", "gemini4.jpg",
    "avalon22-1.jpg", "avalon22-2.jpg", "avalon22-3.jpg", "avalon22-4.jpg",
    "avalon22-5.jpg",
    "42-4.JPG", "42-1.JPG", "42-2.JPG", "42-3.JPG",
    "pizza1.JPG", "pizza2.JPG", "pizza3.JPG", "pizza4.JPG",
    "sky1.jpeg", "sky2.jpeg", "sky3.jpeg", "sky4.jpeg",
    "cortez1.JPG", "cortez2.JPG", "cortez3.JPG", "cortez4.JPG",
    "simons.PNG",
    "merriott1.jpeg", "merriott2.jpeg", "merriott3.jpeg", "merriott4.jpeg",
    "merriott5.jpeg",
    "moss1.JPG", "moss2.JPG", "moss3.JPG", "moss4.JPG", "moss5.JPG",
    "tenebris1.JPG", "tenebris2.JPG", "tenebris3.JPG", "tenebris4.JPG",
    "tenebris5.JPG",
    "muse1.jpg", "muse2.jpg", "muse3.jpg", "muse4.jpg",
    "valley1.jpeg", "valley2.jpeg", "valley3.jpeg", "valley4.jpeg",
    "valley5.jpeg",
    "sauska1.JPG", "sauska2.JPG", "sauska3.JPG", "sauska4.JPG",
    "yacht1.JPG", "yacht2.JPG", "yacht3.JPG", "yacht4.JPG",
    "infinity1.jpg", "infinity2.jpg", "infinity3.jpg", "infinity4.jpg",
    "furia1.JPG", "furia2.JPG", "furia3.JPG", "furia4.JPG",
]

NAMES = [
    "Starbucks", "Al Habtoor Palace", "Velvet Bar & Cafe", "Avalon Hotel & Spa",
    "Gemini Bar", "The Club Avalon", "42 Restaurant (Michelin star)", "PizzaMe",
    "SkyRose Bar", "Cortez Restaurant", "Simon’s burger", "Marriott Hotel",
    "The Moss", "Tenebris vodka", "Cafe Muse", "Valley Budapest", "Sauska Tokaj",
    "Avalon Yacht", "Infinity Hotel", "Furia Restaurant",
]

PHOTO_COUNTS = [4, 4, 4, 4, 4, 5, 4, 4, 4, 4, 1, 5, 5, 5, 4, 5, 4, 4, 4, 4]

LOGOS = {
    "Starbucks": "starbucks-logo.svg",
    "Marriott Hotel": "marriott-logo.svg",
}


def seed_clients():
    """[(name, logo, [filenames]), ...] in the order the page shows them."""
    out = []
    offset = 0
    for name, count in zip(NAMES, PHOTO_COUNTS):
        out.append((name, LOGOS.get(name), POOL[offset:offset + count]))
        offset += count
    return out
