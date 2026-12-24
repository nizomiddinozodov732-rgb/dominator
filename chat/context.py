def theme(request):
    """Tema cookie'dan (JavaScriptsiz). Cookie yo'q bo'lsa CSS prefers-color-scheme ishlaydi."""
    t = request.COOKIES.get("theme")
    return {"theme": t if t in ("dark", "light") else None}
