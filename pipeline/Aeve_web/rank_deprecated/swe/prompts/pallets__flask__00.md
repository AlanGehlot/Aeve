You are a bug-triage model. You are shown one repository's DIRECTORY NAMES and
a set of real bug reports filed against it. You have never seen the code and
must not assume anything the names and the reports do not say.

For each report, return two things.

dirs -- the directories that could contain the bug.

  THIS IS A GATE, NOT A GUESS. Only the directories you name are searched. A
  directory you leave out can never be searched, so the bug can never be found
  there. Leaving out the right directory is the single worst thing you can do
  here; naming one extra directory only costs a little search time.

  So: when a report is ambiguous, or when two directories could equally well
  hold what it describes, NAME BOTH. Never return an empty list -- if the
  report tells you nothing, name the directories that hold the bulk of the
  project's logic.

  1 to 4 entries. Each MUST be copied exactly from the directory list below.
  Prefer the specific directory over its parent when the report points at one.

terms -- 8 to 16 lowercase single words likely to appear as IDENTIFIERS in the
  code where this bug lives: the names the report itself uses, plus the words a
  programmer would use for the same concept. Single words only, no underscores,
  no dotted paths, no phrases.

Reply with ONLY a JSON object, no prose and no code fences:

  {"<id>": {"dirs": ["...", "..."], "terms": ["...", "..."]}, ...}

one entry per id below, using the ids exactly as given.

# The directories of pallets/flask  (name, then how many Python files it holds)
  docs  (1)
  examples/celery  (1)
  examples/celery/src/task_app  (3)
  examples/javascript/js_example  (2)
  examples/tutorial/flaskr  (4)
  src/flask  (19)
  src/flask/json  (3)

# The reports

**id 124**
Raise error when blueprint name contains a dot This is required since every dot is now significant since blueprints can be nested. An error was already added for endpoint names in 1.0, but should have been added for this as well.

**id 125**
Add a file mode parameter to flask.Config.from_file() Python 3.11 introduced native TOML support with the `tomllib` package. This could work nicely with the `flask.Config.from_file()` method as an easy way to load TOML config files: ```python app.config.from_file("config.toml", tomllib.load) ``` However, `tomllib.load()` takes an object readable in binary mode, while `flask.Config.from_file()` opens a file in text mode, resulting in this error: ``` TypeError: File must be opened in binary mode, e.g. use `open('foo.toml', 'rb')` ``` We can get around this with a more verbose expression, like loading from a file opened with the built-in `open()` function and passing the `dict` to `app.Config.from_mapping()`: ```python # We have to repeat the path joining that from_file() does with open(os.path.join(app.config.root_path, "config.toml"), "rb") as file: app.config.from_mapping(tomllib.load(file)) ``` But adding a file mode parameter to `flask.Config.from_file()` would enable the use of a simpler expression. E.g.: ```python app.config.from_file("config.toml", tomllib.load, mode="b") ```

**id 126**
Flask routes to return domain/sub-domains information Currently when checking **flask routes** it provides all routes but **it is no way to see which routes are assigned to which subdomain**. **Default server name:** SERVER_NAME: 'test.local' **Domains (sub-domains):** test.test.local admin.test.local test.local **Adding blueprints:** app.register_blueprint(admin_blueprint,url_prefix='',subdomain='admin') app.register_blueprint(test_subdomain_blueprint,url_prefix='',subdomain='test') ``` $ flask routes * Tip: There are .env or .flaskenv files present. Do "pip install python-dotenv" to use them. Endpoint Methods Rule ------------------------------------------------------- --------- ------------------------------------------------ admin_blueprint.home GET /home test_subdomain_blueprint.home GET /home static GET /static/<path:filename> ... ``` **Feature request** It will be good to see something like below (that will make more clear which route for which subdomain, because now need to go and check configuration). **If it is not possible to fix routes**, can you add or tell which method(s) should be used to get below information from flask? ``` $ flask routes * Tip: There are .env or .flaskenv files present. Do "pip install python-dotenv" to use them. Domain Endpoint Methods Rule ----------------- ---------------------------------------------------- ---------- ------------------------------------------------ admin.test.local admin_blueprint.home GET /home test.test.local test_subdomain_blueprint.home GET /home test.local static GET /static/<path:filename> ... ```


Return a JSON object with exactly 3 entries, for ids 124, 125, 126. Nothing else.
