"""MCDA 5540 software evaluation — portable private web application."""
import atexit
import os
import secrets
from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for
from mysql.connector import Error as MySQLError
from connection import Connection, TABLES, SMU_DATA, ident

app = Flask(__name__)
app.secret_key = secrets.token_hex(32)
app.config.update(MAX_CONTENT_LENGTH=65*1024*1024, SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SAMESITE='Strict', TRUSTED_HOSTS=['127.0.0.1', 'localhost'])
state = Connection()
atexit.register(state.close)

@app.context_processor
def setup_context():
    if 'csrf' not in session:
        session['csrf'] = secrets.token_hex(24)
    return dict(connected=state.ready, connection_label=state.label, csrf=session['csrf'])

@app.before_request
def guard():
    if request.method == 'POST':
        if not secrets.compare_digest(request.form.get('csrf', ''), session.get('csrf', '!')):
            abort(400, 'Invalid form token. Reload the page and try again.')
    if request.endpoint not in ('connect', 'schema', 'disconnect', 'static') and not state.ready:
        return redirect(url_for('schema' if state.config else 'connect'))

@app.after_request
def private_response(response):
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response

@app.route('/connect', methods=['GET','POST'])
def connect():
    if state.config:
        return redirect(url_for('index' if state.ready else 'schema'))
    if request.method == 'POST':
        state.close()
        try:
            mode = request.form['mode']
            if mode not in ('ssh','direct'):
                raise ValueError('Choose a connection mode.')
            database = request.form['mysql_database'].strip()
            ident(database)
            if database.lower() in ('mysql','sys','information_schema','performance_schema'):
                raise ValueError('Choose a project database, not a system database.')
            if mode == 'ssh':
                state.connect_ssh(request.form['ssh_host'].strip(), int(request.form['ssh_port']),
                                  request.form['ssh_user'].strip(), request.form['ssh_password'], request.form['fingerprint'])
            host, port = state.endpoint(request.form['mysql_host'].strip(), int(request.form['mysql_port']))
            state.config = dict(host=host, port=port, user=request.form['mysql_user'].strip(),
                                password=request.form['mysql_password'], connection_timeout=10)
            state.database = database
            state.mode = mode
            state.label = database + ' · ' + (request.form['ssh_host'] if mode == 'ssh' else request.form['mysql_host'])
            state.inspect()
            return redirect(url_for('schema'))
        except Exception as exc:
            state.close()
            flash('Connection failed: ' + safe_error(exc))
    return render_template('connect.html')


def safe_error(exc):
    # Avoid showing connection strings, credentials or raw dataset contents.
    if isinstance(exc, ValueError):
        if type(exc).__name__ in ('JSONDecodeError','UnicodeDecodeError'):
            return 'Invalid JSON file or encoding.'
        return str(exc)
    if isinstance(exc, MySQLError):
        return f'MySQL error {exc.errno}: check credentials, permissions, server availability and schema.'
    return type(exc).__name__ + ': check server availability, permissions, credentials and file path.'

@app.route('/schema', methods=['GET','POST'])
def schema():
    if not state.config:
        return redirect(url_for('connect'))
    if state.ready:
        return redirect(url_for('index'))
    try:
        status = state.inspect()
        if request.method == 'POST':
            action = request.form.get('action')
            seed = request.form.get('seed') == 'yes' and action != 'use'
            if action == 'reset' and request.form.get('confirm') != 'RESET ' + state.database:
                raise ValueError('Type RESET followed by the exact database name to confirm.')
            if action not in ('use','create','reset'):
                raise ValueError('Select a schema action.')
            if action == 'create' and status['present']:
                raise ValueError('Project tables already exist. Select use or reset.')
            if action == 'reset' and status['incompatible']:
                raise ValueError('Incompatible objects detected; resolve manually first.')
            # Read/validate data and authenticate to Mongo before any destructive DDL.
            docs = state.mongo_documents(request.form, request.files.get('dataset')) if seed else None
            state.prepare(action)
            if docs is not None:
                state.import_documents(docs)
                flash(f'Imported {len(docs)} products and {sum(len(d["scores"]) for d in docs)} evaluations.')
            state.ready = True
            return redirect(url_for('index'))
    except Exception as exc:
        flash('Setup could not finish: ' + safe_error(exc) + ' Check schema status before retrying. MySQL table changes may already have been committed.')
        try:
            status = state.inspect()
        except Exception:
            return render_template('setup_error.html')
    return render_template('schema.html', status=status, database=state.database, smu_data=SMU_DATA)

@app.post('/disconnect')
def disconnect():
    state.close()
    session.clear()
    return redirect(url_for('connect'))

@app.errorhandler(MySQLError)
def database_error(exc):
    return render_template('setup_error.html', error=safe_error(exc)), 503

# Ranking criteria: form value -> SQL expression + display label.
CRITERIA = {
    "friendliness": ("AVG(E.Friendliness)", "Friendliness"),
    "price": ("AVG(E.Price)", "Price"),
    "features": ("AVG(E.Features)", "Features"),
    "accuracy": ("AVG(E.Accuracy)", "Accuracy"),
    "overall": ("(AVG(E.Friendliness) + AVG(E.Price) + AVG(E.Features)"
                " + AVG(E.Accuracy)) / 4", "Overall average"),
}


def get_db():
    conn = state.mysql()
    g.db_connections = getattr(g, 'db_connections', []) + [conn]
    return conn


@app.teardown_request
def close_request_connections(exc):
    for conn in getattr(g, 'db_connections', []):
        try:
            conn.close()
        except Exception:
            pass


# ---------------------------------------------------------------- home
@app.route("/")
def index():
    return render_template("index.html", tables=TABLES)


# ------------------------------------------------- Task 5.1: show table
@app.route("/tables/<name>")
def show_table(name):
    if name not in TABLES:
        flash(f"Unknown table: {name}")
        return redirect(url_for("index"))
    conn = get_db()
    cur = conn.cursor()
    cur.execute(f"SELECT * FROM `{name}` LIMIT 200")
    columns = [d[0] for d in cur.description]
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return render_template("table.html", table=name,
                           columns=columns, rows=rows)


# --------------------------------------- Task 5.2a: user + their evaluation
@app.route("/add/evaluation", methods=["GET", "POST"])
def add_evaluation():
    conn = get_db()
    cur = conn.cursor()
    # Software dropdown for the form.
    cur.execute("SELECT SoftwareID, Brand FROM Software ORDER BY Brand")
    software_list = cur.fetchall()

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip() or None
        software_id = request.form.get("software_id")
        try:
            scores = {
                k: int(request.form.get(k, 0))
                for k in ("friendliness", "price", "features", "accuracy")
            }
        except ValueError:
            flash("All four scores must be whole numbers.")
            return render_template("add_evaluation.html",
                                   software_list=software_list)
        if not username or not software_id:
            flash("Username and software are required.")
            return render_template("add_evaluation.html",
                                   software_list=software_list)
        if any(v < 1 or v > 10 for v in scores.values()):
            flash("Scores must be between 1 and 10.")
            return render_template("add_evaluation.html",
                                   software_list=software_list)
        try:
            # One transaction, two tables: User (+ RegisteredUser) and
            # Evaluation. Any failure rolls the whole thing back.
            cur.execute(
                "INSERT INTO `User` (Email, RegisterDate) "
                "VALUES (%s, CURDATE())", (email,))
            user_id = cur.lastrowid
            cur.execute(
                "INSERT INTO RegisteredUser (UserID, Username) "
                "VALUES (%s, %s)", (user_id, username))
            cur.execute(
                """INSERT INTO Evaluation
                       (UserID, SoftwareID, Friendliness, Price,
                        Features, Accuracy, EvalDate)
                   VALUES (%s, %s, %s, %s, %s, %s, CURDATE())""",
                (user_id, software_id, scores["friendliness"],
                 scores["price"], scores["features"], scores["accuracy"]))
            conn.commit()
            flash(f"Evaluation saved — user '{username}' and their "
                  f"review are in the database.")
            return redirect(url_for("show_table", name="Evaluation"))
        except MySQLError as e:
            conn.rollback()
            flash(f"Could not save: {e.msg}")
    cur.close()
    conn.close()
    return render_template("add_evaluation.html",
                           software_list=software_list)


# --------------------------------------- Task 5.2b: software + its features
@app.route("/add/software", methods=["GET", "POST"])
def add_software():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT TypeID, TypeName FROM ProductType ORDER BY TypeName")
    types = cur.fetchall()
    cur.execute("SELECT FeatureID, FeatureName FROM Feature ORDER BY FeatureName")
    features = cur.fetchall()

    if request.method == "POST":
        brand = request.form.get("brand", "").strip()
        type_id = request.form.get("type_id")
        release_date = request.form.get("release_date") or None
        feature_ids = request.form.getlist("feature_ids")
        if not brand or not type_id:
            flash("Brand and product type are required.")
            return render_template("add_software.html",
                                   types=types, features=features)
        try:
            # One transaction, two tables: Software and SoftwareFeature.
            cur.execute(
                "INSERT INTO Software (Brand, TypeID, ReleaseDate) "
                "VALUES (%s, %s, %s)", (brand, type_id, release_date))
            software_id = cur.lastrowid
            for fid in feature_ids:
                cur.execute(
                    "INSERT INTO SoftwareFeature (SoftwareID, FeatureID) "
                    "VALUES (%s, %s)", (software_id, fid))
            conn.commit()
            flash(f"Software '{brand}' added with "
                  f"{len(feature_ids)} feature(s).")
            return redirect(url_for("show_table", name="Software"))
        except MySQLError as e:
            conn.rollback()
            flash(f"Could not save: {e.msg}")
    cur.close()
    conn.close()
    return render_template("add_software.html", types=types,
                           features=features)


# --------------------------------- Task 5.3: N-best / N-worst + compare
@app.route("/rankings", methods=["GET", "POST"])
def rankings():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT TypeID, TypeName FROM ProductType ORDER BY TypeName")
    types = cur.fetchall()
    results = None
    params = {"n": 5, "criterion": "overall", "direction": "best",
              "type_id": "0"}
    if request.method == "POST":
        try:
            n = int(request.form.get("n", 5))
        except ValueError:
            n = 5
        n = max(1, min(n, 50))
        criterion = request.form.get("criterion", "overall")
        if criterion not in CRITERIA:
            criterion = "overall"
        direction = "DESC" if request.form.get("direction",
                                               "best") == "best" else "ASC"
        type_id = request.form.get("type_id", "0")
        expr, label = CRITERIA[criterion]
        query = f"""
            SELECT S.Brand, PT.TypeName,
                   AVG(E.Friendliness) AS avg_friendliness,
                   AVG(E.Price) AS avg_price,
                   AVG(E.Features) AS avg_features,
                   AVG(E.Accuracy) AS avg_accuracy,
                   {expr} AS score
            FROM Software S
            JOIN ProductType PT ON S.TypeID = PT.TypeID
            JOIN Evaluation E ON E.SoftwareID = S.SoftwareID
            WHERE (%s = '0' OR S.TypeID = %s)
            GROUP BY S.SoftwareID, S.Brand, PT.TypeName
            ORDER BY score {direction}
            LIMIT %s
        """
        curd = conn.cursor(dictionary=True)
        curd.execute(query, (type_id, type_id, n))
        results = curd.fetchall()
        curd.close()
        params = {"n": n, "criterion": criterion,
                  "direction": "best" if direction == "DESC" else "worst",
                  "type_id": type_id,
                  "label": label}
    cur.close()
    conn.close()
    return render_template("rankings.html", types=types,
                           results=results, params=params,
                           criteria=CRITERIA)


@app.route("/compare", methods=["GET", "POST"])
def compare():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT SoftwareID, Brand FROM Software ORDER BY Brand")
    software_list = cur.fetchall()
    results = None
    if request.method == "POST":
        ids = [i for i in request.form.getlist("software_ids") if i.isdigit()]
        if len(ids) < 2:
            flash("Pick at least two products to compare.")
        else:
            placeholders = ", ".join(["%s"] * len(ids))
            curd = conn.cursor(dictionary=True)
            curd.execute(f"""
                SELECT S.Brand,
                       COUNT(E.EvaluationID) AS num_reviews,
                       AVG(E.Friendliness) AS avg_friendliness,
                       AVG(E.Price) AS avg_price,
                       AVG(E.Features) AS avg_features,
                       AVG(E.Accuracy) AS avg_accuracy,
                       (AVG(E.Friendliness) + AVG(E.Price)
                        + AVG(E.Features) + AVG(E.Accuracy)) / 4 AS overall
                FROM Software S
                LEFT JOIN Evaluation E ON E.SoftwareID = S.SoftwareID
                WHERE S.SoftwareID IN ({placeholders})
                GROUP BY S.SoftwareID, S.Brand
            """, ids)
            results = curd.fetchall()
            curd.close()
    cur.close()
    conn.close()
    return render_template("compare.html", software_list=software_list,
                           results=results)


@app.route("/search", methods=["GET", "POST"])
def search():
    results = None
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT TypeID, TypeName FROM ProductType ORDER BY TypeName")
    types = cur.fetchall()
    if request.method == "POST":
        brand = "%" + request.form.get("brand", "").strip() + "%"
        type_id = request.form.get("type_id", "0")
        min_score = request.form.get("min_score", "").strip()
        try:
            min_score = float(min_score) if min_score else None
        except ValueError:
            min_score = None
        curd = conn.cursor(dictionary=True)
        curd.execute("""
            SELECT S.Brand, PT.TypeName,
                   AVG(E.Friendliness) AS avg_friendliness,
                   AVG(E.Price) AS avg_price,
                   AVG(E.Features) AS avg_features,
                   AVG(E.Accuracy) AS avg_accuracy
            FROM Software S
            JOIN ProductType PT ON S.TypeID = PT.TypeID
            LEFT JOIN Evaluation E ON E.SoftwareID = S.SoftwareID
            WHERE S.Brand LIKE %s AND (%s = '0' OR S.TypeID = %s)
            GROUP BY S.SoftwareID, S.Brand, PT.TypeName
            HAVING (%s IS NULL OR
                    (AVG(E.Friendliness) + AVG(E.Price) + AVG(E.Features)
                     + AVG(E.Accuracy)) / 4 >= %s)
            ORDER BY S.Brand
        """, (brand, type_id, type_id, min_score, min_score))
        results = curd.fetchall()
        curd.close()
    cur.close()
    conn.close()
    return render_template("search.html", types=types, results=results)


if __name__ == "__main__":
    port = int(os.environ.get('APP_PORT', '5000'))
    print(f'\nOpen http://127.0.0.1:{port}\n', flush=True)
    from waitress import serve
    serve(app, host='127.0.0.1', port=port, threads=1, channel_timeout=900)
