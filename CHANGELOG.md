# Změny

## 0.1.2

- Klient posílá přihlášení a tokeny pouze na rozhraní portálu Sunways. Při přesměrování požadavek zastaví.
- Chybové zprávy neobsahují text odpovědi portálu, název elektrárny ani adresu požadavku. Chybná odpověď se odliší od odmítnutého přihlášení.
- Po získání nového tokenu se obnoví interval kontroly jeho platnosti. Prázdný seznam měničů si integrace vyžádá znovu při dalším načtení.

## 0.1.1

- Opětovné přihlášení zahazuje původní počáteční token a ověřuje nové údaje.
- Senzory měničů se doplní i při pozdějším obnovení dostupnosti detailů.
- Výpadek detailů nepředkládá stará měření jako nová data.
