# BrettenWood Projects website

Flask site with an admin portal at `/bw-admin-portal`. Content lives in `data/brettenwood.db` (SQLite) and photos in `static/images/`.

## Run it on your computer

```powershell
py -m venv venv
venv\Scripts\pip install -r requirements.txt
copy .env.example .env    # then set BW_ADMIN_PASSWORD
venv\Scripts\python app.py
```

Open http://localhost:5000.

## Going live

- The host needs a permanent disk. `data/` and `static/images/` hold everything added in the admin portal.
- Copy `data/brettenwood.db` to the server yourself. It is not in git.
- Set `BW_ADMIN_PASSWORD` and `BW_HTTPS=1` on the server.
- Start it with `gunicorn app:app` on Linux.
- Back up `data/` and `static/images/` regularly.

## Good to know

- Starting text and the admin forms are described in `content.py`. Anything saved in the admin portal wins over it.
- Forgot the admin password? Run `flask --app app reset-admin-password`, then log in with `BW_ADMIN_PASSWORD`.
