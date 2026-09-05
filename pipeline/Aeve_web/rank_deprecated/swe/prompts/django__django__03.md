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

# The directories of django/django  (name, then how many Python files it holds)
  django  (3)
  django/apps  (3)
  django/bin  (1)
  django/conf  (2)
  django/conf/locale  (1)
  django/conf/locale/ar  (2)
  django/conf/locale/ar_DZ  (2)
  django/conf/locale/az  (2)
  django/conf/locale/bg  (2)
  django/conf/locale/bn  (2)
  django/conf/locale/bs  (2)
  django/conf/locale/ca  (2)
  django/conf/locale/cs  (2)
  django/conf/locale/cy  (2)
  django/conf/locale/da  (2)
  django/conf/locale/de  (2)
  django/conf/locale/de_CH  (2)
  django/conf/locale/el  (2)
  django/conf/locale/en  (2)
  django/conf/locale/en_AU  (2)
  django/conf/locale/en_GB  (2)
  django/conf/locale/eo  (2)
  django/conf/locale/es  (2)
  django/conf/locale/es_AR  (2)
  django/conf/locale/es_CO  (2)
  django/conf/locale/es_MX  (2)
  django/conf/locale/es_NI  (2)
  django/conf/locale/es_PR  (2)
  django/conf/locale/et  (2)
  django/conf/locale/eu  (2)
  django/conf/locale/fa  (2)
  django/conf/locale/fi  (2)
  django/conf/locale/fr  (2)
  django/conf/locale/fy  (2)
  django/conf/locale/ga  (2)
  django/conf/locale/gd  (2)
  django/conf/locale/gl  (2)
  django/conf/locale/he  (2)
  django/conf/locale/hi  (2)
  django/conf/locale/hr  (2)
  django/conf/locale/hu  (2)
  django/conf/locale/id  (2)
  django/conf/locale/is  (2)
  django/conf/locale/it  (2)
  django/conf/locale/ja  (2)
  django/conf/locale/ka  (2)
  django/conf/locale/km  (2)
  django/conf/locale/kn  (2)
  django/conf/locale/ko  (2)
  django/conf/locale/lt  (2)
  django/conf/locale/lv  (2)
  django/conf/locale/mk  (2)
  django/conf/locale/ml  (2)
  django/conf/locale/mn  (2)
  django/conf/locale/nb  (2)
  django/conf/locale/nl  (2)
  django/conf/locale/nn  (2)
  django/conf/locale/pl  (2)
  django/conf/locale/pt  (2)
  django/conf/locale/pt_BR  (2)
  django/conf/locale/ro  (2)
  django/conf/locale/ru  (2)
  django/conf/locale/sk  (2)
  django/conf/locale/sl  (2)
  django/conf/locale/sq  (2)
  django/conf/locale/sr  (2)
  django/conf/locale/sr_Latn  (2)
  django/conf/locale/sv  (2)
  django/conf/locale/ta  (2)
  django/conf/locale/te  (2)
  django/conf/locale/th  (2)
  django/conf/locale/tr  (2)
  django/conf/locale/uk  (2)
  django/conf/locale/uz  (2)
  django/conf/locale/vi  (2)
  django/conf/locale/zh_Hans  (2)
  django/conf/locale/zh_Hant  (2)
  django/conf/urls  (3)
  django/contrib  (1)
  django/contrib/admin  (15)
  django/contrib/admin/bin  (1)
  django/contrib/admin/migrations  (4)
  django/contrib/admin/templatetags  (6)
  django/contrib/admin/views  (4)
  django/contrib/admindocs  (6)
  django/contrib/auth  (19)
  django/contrib/auth/handlers  (2)
  django/contrib/auth/management  (1)
  django/contrib/auth/management/commands  (2)
  django/contrib/auth/migrations  (13)
  django/contrib/contenttypes  (8)
  django/contrib/contenttypes/management  (1)
  django/contrib/contenttypes/management/commands  (1)
  django/contrib/contenttypes/migrations  (3)
  django/contrib/flatpages  (9)
  django/contrib/flatpages/migrations  (2)
  django/contrib/flatpages/templatetags  (2)
  django/contrib/gis  (8)
  django/contrib/gis/admin  (3)
  django/contrib/gis/db  (1)
  django/contrib/gis/db/backends  (2)
  django/contrib/gis/db/backends/base  (5)
  django/contrib/gis/db/backends/mysql  (6)
  django/contrib/gis/db/backends/oracle  (8)
  django/contrib/gis/db/backends/postgis  (10)
  django/contrib/gis/db/backends/spatialite  (9)
  django/contrib/gis/db/models  (6)
  django/contrib/gis/db/models/sql  (2)
  django/contrib/gis/forms  (3)
  django/contrib/gis/gdal  (13)
  django/contrib/gis/gdal/prototypes  (7)
  django/contrib/gis/gdal/raster  (5)
  django/contrib/gis/geoip2  (3)
  django/contrib/gis/geos  (14)
  django/contrib/gis/geos/prototypes  (10)
  django/contrib/gis/management/commands  (2)
  django/contrib/gis/serializers  (2)
  django/contrib/gis/sitemaps  (3)
  django/contrib/gis/utils  (5)
  django/contrib/humanize  (2)
  django/contrib/humanize/templatetags  (2)
  django/contrib/messages  (8)
  django/contrib/messages/storage  (5)
  django/contrib/postgres  (12)
  django/contrib/postgres/aggregates  (4)
  django/contrib/postgres/fields  (7)
  django/contrib/postgres/forms  (5)
  django/contrib/redirects  (5)
  django/contrib/redirects/migrations  (2)
  django/contrib/sessions  (7)
  django/contrib/sessions/backends  (7)
  django/contrib/sessions/management/commands  (1)
  django/contrib/sessions/migrations  (2)
  django/contrib/sitemaps  (3)
  django/contrib/sitemaps/management/commands  (1)
  django/contrib/sites  (9)
  django/contrib/sites/migrations  (3)
  django/contrib/staticfiles  (10)
  django/contrib/staticfiles/management/commands  (3)
  django/contrib/syndication  (3)
  django/core  (8)
  django/core/cache  (2)
  django/core/cache/backends  (7)
  django/core/checks  (10)
  django/core/checks/compatibility  (1)
  django/core/checks/security  (4)
  django/core/files  (10)
  django/core/handlers  (5)
  django/core/mail  (3)
  django/core/mail/backends  (7)
  django/core/management  (6)
  django/core/management/commands  (24)
  django/core/serializers  (6)
  django/core/servers  (2)
  django/db  (3)
  django/db/backends  (4)
  django/db/backends/base  (9)
  django/db/backends/dummy  (3)
  django/db/backends/mysql  (10)
  django/db/backends/oracle  (11)
  django/db/backends/postgresql  (8)
  django/db/backends/sqlite3  (8)
  django/db/migrations  (14)
  django/db/migrations/operations  (6)
  django/db/models  (16)
  django/db/models/fields  (9)
  django/db/models/functions  (7)
  django/db/models/sql  (7)
  django/dispatch  (2)
  django/forms  (9)
  django/http  (5)
  django/middleware  (9)
  django/template  (14)
  django/template/backends  (6)
  django/template/loaders  (6)
  django/templatetags  (6)
  django/test  (8)
  django/urls  (7)
  django/utils  (42)
  django/utils/translation  (5)
  django/views  (6)
  django/views/decorators  (8)
  django/views/generic  (6)
  docs  (1)
  docs/_ext  (1)
  scripts  (1)

# The reports

**id 63**
Refactor AutocompleteJsonView to support extra fields in autocomplete response Description (last modified by mrts) Adding data attributes to items in ordinary non-autocomplete foreign key fields that use forms.widgets.Select-based widgets is relatively easy. This enables powerful and dynamic admin site customizations where fields from related models are updated immediately when users change the selected item. However, adding new attributes to autocomplete field results currently requires extending contrib.admin.views.autocomplete.AutocompleteJsonView and fully overriding the AutocompleteJsonView.get() method. Here's an example: class MyModelAdmin(admin.ModelAdmin): def get_urls(self): return [ path('autocomplete/', CustomAutocompleteJsonView.as_view(admin_site=self.admin_site)) if url.pattern.match('autocomplete/') else url for url in super().get_urls() ] class CustomAutocompleteJsonView(AutocompleteJsonView): def get(self, request, *args, **kwargs): self.term, self.model_admin, self.source_field, to_field_name = self.process_request(request) if not self.has_perm(request): raise PermissionDenied self.object_list = self.get_queryset() context = self.get_context_data() return JsonResponse({ 'results': [ {'id': str(getattr(obj, to_field_name)), 'text': str(obj), 'notes': obj.notes} # <-- customization here for obj in context['object_list'] ], 'pagination': {'more': context['page_obj'].has_next()}, }) The problem with this is that as AutocompleteJsonView.get() keeps evolving, there's quite a lot of maintenance overhead required to catch up. The solutions is simple, side-effect- and risk-free: adding a result customization extension point to get() by moving the lines that construct the results inside JsonResponse constructor to a separate method. So instead of return JsonResponse({ 'results': [ {'id': str(getattr(obj, to_field_name)), 'text': str(obj)} for obj in context['object_list'] ], 'pagination': {'more': context['page_obj'].has_next()}, }) there would be return JsonResponse({ 'results': [ self.serialize_result(obj, to_field_name) for obj in context['object_list'] ], 'pagination': {'more': context['page_obj'].has_next()}, }) where serialize_result() contains th ... [truncated]

**id 64**
method_decorator() should preserve wrapper assignments Description the function that is passed to the decorator is a partial object and does not have any of the attributes expected from a function i.e. __name__, __module__ etc... consider the following case def logger(func): @wraps(func) def inner(*args, **kwargs): try: result = func(*args, **kwargs) except Exception as e: result = str(e) finally: logger.debug(f"{func.__name__} called with args: {args} and kwargs: {kwargs} resulting: {result}") return inner class Test: @method_decorator(logger) def hello_world(self): return "hello" Test().test_method() This results in the following exception AttributeError: 'functools.partial' object has no attribute '__name__'

**id 65**
Wrong URL generated by get_admin_url for readonly field in custom Admin Site Description When a model containing a ForeignKey field is viewed (or edited) in a custom Admin Site, and that ForeignKey field is listed in readonly_fields, the url generated for the link is /admin/... instead of /custom-admin/.... This appears to be caused by the following line in django.contrib.admin.helpers get_admin_url: url = reverse(url_name, args=[quote(remote_obj.pk)]) Other parts of the admin use the current_app keyword parameter to identify the correct current name of the Admin Site. (See django.contrib.admin.options.ModelAdmin response_add as just one example) I have been able to correct this specific issue by replacing the above line with: url = reverse( url_name, args=[quote(remote_obj.pk)], current_app=self.model_admin.admin_site.name ) However, I don't know if there are any side effects and I have not yet run the full suite of tests on this. Mostly looking for feedback whether I'm on the right track.

**id 66**
Remaking table with unique constraint crashes on SQLite. Description In Django 4.0a1, this model: class Tag(models.Model): name = models.SlugField(help_text="The tag key.") value = models.CharField(max_length=150, help_text="The tag value.") class Meta: ordering = ["name", "value"] constraints = [ models.UniqueConstraint( "name", "value", name="unique_name_value", ) ] def __str__(self): return f"{self.name}={self.value}" with these migrations, using sqlite: class Migration(migrations.Migration): initial = True dependencies = [ ] operations = [ migrations.CreateModel( name='Tag', fields=[ ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')), ('name', models.SlugField(help_text='The tag key.')), ('value', models.CharField(help_text='The tag value.', max_length=200)), ], options={ 'ordering': ['name', 'value'], }, ), migrations.AddConstraint( model_name='tag', constraint=models.UniqueConstraint(django.db.models.expressions.F('name'), django.db.models.expressions.F('value'), name='unique_name_value'), ), ] class Migration(migrations.Migration): dependencies = [ ('myapp', '0001_initial'), ] operations = [ migrations.AlterField( model_name='tag', name='value', field=models.CharField(help_text='The tag value.', max_length=150), ), ] raises this error: manage.py migrate Operations to perform: Apply all migrations: admin, auth, contenttypes, myapp, sessions Running migrations: Applying myapp.0002_alter_tag_value...python-BaseException Traceback (most recent call last): File "D:\Projects\Development\sqliteerror\.venv\lib\site-packages\django\db\backends\utils.py", line 84, in _execute return self.cursor.execute(sql, params) File "D:\Projects\Development\sqliteerror\.venv\lib\site-packages\django\db\backends\sqlite3\base.py", line 416, in execute return Database.Cursor.execute(self, query, params) sqlite3.OperationalError: the "." operator prohibited in index expressions The above exception was the direct cause of the following exception: Traceback (most recent call last): File "D:\Projects\Development\sqliteerror\.venv\lib\site-packages\django\core\management\base.py", line 373, in run_from_argv self.execute(*args, **cmd_opt ... [truncated]

**id 67**
RenameModel with db_table should be a noop. Description A RenameModel operation that already has db_table defined must be a noop. In Postgres, it drops and recreates foreign key constraints. In sqlite it recreates the table (as expected for a table renaming).

**id 68**
Remove "for = ..." from MultiWidget's <label>. Description The instance from Raw MultiWidget class generate id_for_label like f'{id_}0' It has not sense. For example ChoiceWidget has self.add_id_index and I can decide it myself, how I will see label_id - with or without index. I think, it is better to remove completely id_for_label method from MultiWidget Class.

**id 69**
URLField throws ValueError instead of ValidationError on clean Description forms.URLField( ).clean('////]@N.AN') results in: ValueError: Invalid IPv6 URL Traceback (most recent call last): File "basic_fuzzer.py", line 22, in TestOneInput File "fuzzers.py", line 350, in test_forms_URLField File "django/forms/fields.py", line 151, in clean File "django/forms/fields.py", line 136, in run_validators File "django/core/validators.py", line 130, in __call__ File "urllib/parse.py", line 440, in urlsplit

**id 70**
ExpressionWrapper for ~Q(pk__in=[]) crashes. Description (last modified by Stefan Brand) Problem Description I'm reducing some Q objects (similar to what is described in ticket:32554. Everything is fine for the case where the result is ExpressionWrapper(Q(pk__in=[])). However, when I reduce to ExpressionWrapper(~Q(pk__in=[])) the query breaks. Symptoms Working for ExpressionWrapper(Q(pk__in=[])) print(queryset.annotate(foo=ExpressionWrapper(Q(pk__in=[]), output_field=BooleanField())).values("foo").query) SELECT 0 AS "foo" FROM "table" Not working for ExpressionWrapper(~Q(pk__in=[])) print(queryset.annotate(foo=ExpressionWrapper(~Q(pk__in=[]), output_field=BooleanField())).values("foo").query) SELECT AS "foo" FROM "table"

**id 71**
MigrationRecorder does not obey db_router allow_migrate rules Description Hi, We have a multi-db setup. We have one connection that is for the django project, and several connections that talk to other dbs for information (ie models with managed = False). Django should only create tables in the first connection, never in any of the other connections. We have a simple router that does the following: class Router(object): def allow_migrate(self, db, model): if db == 'default': return True return False Current Behaviour We run our functional tests and the migrate command is called against each connection when the test databases are created (see django/test/runner.py, setup_databases, line 300-ish, which calls django/db/backends/creation.py, create_test_db, line 377-ish) When this migrate runs, it tries to apply our migrations, which tries to record that a migration has been applied (see django/db/migrations/executor.py, apply_migration, which has several calls to self.recorder.record_applied). The first thing that record_applied does is a call to self.ensure_schema() (see django/db/migrations/recorder.py, record_applied, lien 66-ish). ensure_schema checks to see if the Migration model is in the tables in the connection. If it does not find the table then it tries to create the table. I believe that this is incorrect behaviour when a db_router has been provided. If using the router above, my expectation would be that the table is not created on any connection other than the 'default' connection. Looking at the other methods on the MigrationRecorder, I would expect that there will be similar issues with applied_migrations and record_unapplied.

**id 72**
Subquery.as_sql() generates invalid SQL. Description (last modified by M1ha Shvn) Since ​this commit Subquery.as_sql(...) method returns incorrect SQL removing first and last symbols instead of absent breakets. Adding Subquery().query.subquery = True attribute fixes the problem. From my point of view, it should be set in Subquery constructor. from django.db import connection from apps.models import App q = Subquery(App.objects.all()) print(str(q.query)) # Output SQL is valid: # 'SELECT "apps_app"."id", "apps_app"."name" FROM "apps_app"' print(q.as_sql(q.query.get_compiler('default'), connection)) # Outptut SQL is invalid (no S letter at the beggining and " symbol at the end): # ('(ELECT "apps_app"."id", "apps_app"."name" FROM "apps_app)', ()) q.query.subquery = True print(q.as_sql(q.query.get_compiler('default'), connection)) # Outputs correct result ('(SELECT "apps_app"."id", "apps_app"."name" FROM "apps_app")', ())

**id 73**
Messages framework incorrectly serializes/deserializes extra_tags when it's an empty string Description When a message is serialised and then deserialised with any of the built in storage backends, then extra_tags=="" is converted to extra_tags==None. This is because MessageEncoder checks for the truthyness of extra_tags rather than checking it is not None. To replicate this bug >>> from django.conf import settings >>> settings.configure() # Just to allow the following import >>> from django.contrib.messages.storage.base import Message >>> from django.contrib.messages.storage.cookie import MessageEncoder, MessageDecoder >>> original_message = Message(10, "Here is a message", extra_tags="") >>> encoded_message = MessageEncoder().encode(original_message) >>> decoded_message = MessageDecoder().decode(encoded_message) >>> original_message.extra_tags == "" True >>> decoded_message.extra_tags is None True Effect of the bug in application behaviour This error occurred in the wild with a template tag similar to the following: {% if x not in message.extra_tags %} When the message was displayed as part of a redirect, it had been serialised and deserialized which meant that extra_tags was None instead of the empty string. This caused an error. It's important to note that this bug affects all of the standard API (messages.debug, messages.info etc. all have a default value of extra_tags equal to "").

**id 74**
Dev Server fails to restart after adding BASE_DIR to TEMPLATES[0]['DIRS'] in settings Description Repro steps: $ pip install -U django $ django-admin startproject <name> Open settings.py, copy the BASE_DIR variable from line 16 and paste it into the empty DIRS list on line 57 $ ./manage.py runserver Back in your IDE, save a file and watch the dev server *NOT* restart. Back in settings.py, remove BASE_DIR from the templates DIRS list. Manually CTRL-C your dev server (as it won't restart on its own when you save), restart the dev server. Now return to your settings.py file, re-save it, and notice the development server once again detects changes and restarts. This bug prevents the dev server from restarting no matter where you make changes - it is not just scoped to edits to settings.py.

**id 75**
SimpleLazyObject doesn't implement __radd__ Description Technically, there's a whole bunch of magic methods it doesn't implement, compared to a complete proxy implementation, like that of wrapt.ObjectProxy, but __radd__ being missing is the one that's biting me at the moment. As far as I can tell, the implementation can't just be __radd__ = new_method_proxy(operator.radd) because that doesn't exist, which is rubbish. __radd__ = new_method_proxy(operator.attrgetter("__radd__")) also won't work because types may not have that attr, and attrgetter doesn't supress the exception (correctly) The minimal implementation I've found that works for me is: def __radd__(self, other): if self._wrapped is empty: self._setup() return other + self._wrapped

**id 76**
Fix handling empty string for If-Modified-Since header Description Empty string used to be ignored for If-Modified-Since header, but now raises exception since d6aff369ad3. Fix handling empty string for If-Modified-Since header Description Empty string used to be ignored for If-Modified-Since header, but now raises exception since d6aff369ad3.

**id 77**
RenameIndex() crashes when unnamed index is moving backward and forward. Description RenameIndex() should restore the old auto-generated name when an unnamed index for unique_together is moving backward. Now re-applying RenameIndex() crashes. For example: tests/migrations/test_operations.py diff --git a/tests/migrations/test_operations.py b/tests/migrations/test_operations.py index cfd28b1b39..c0a55023bb 100644 a b class OperationTests(OperationTestBase): 29882988 with connection.schema_editor() as editor, self.assertNumQueries(0): 29892989 operation.database_backwards(app_label, editor, new_state, project_state) 29902990 self.assertIndexNameExists(table_name, "new_pony_test_idx") 2991 # Re-apply renaming. 2992 with connection.schema_editor() as editor: 2993 operation.database_forwards(app_label, editor, project_state, new_state) 2994 self.assertIndexNameExists(table_name, "new_pony_test_idx") 29912995 # Deconstruction. 29922996 definition = operation.deconstruct() 29932997 self.assertEqual(definition[0], "RenameIndex") crashes on PostgreSQL: django.db.utils.ProgrammingError: relation "new_pony_test_idx" already exists

**id 78**
Models migration with change field foreign to many and deleting unique together. Description (last modified by Simon Charette) I have models like class Authors(models.Model): project_data_set = models.ForeignKey( ProjectDataSet, on_delete=models.PROTECT ) state = models.IntegerField() start_date = models.DateField() class Meta: unique_together = (('project_data_set', 'state', 'start_date'),) and class DataSet(models.Model): name = models.TextField(max_length=50) class Project(models.Model): data_sets = models.ManyToManyField( DataSet, through='ProjectDataSet', ) name = models.TextField(max_length=50) class ProjectDataSet(models.Model): """ Cross table of data set and project """ data_set = models.ForeignKey(DataSet, on_delete=models.PROTECT) project = models.ForeignKey(Project, on_delete=models.PROTECT) class Meta: unique_together = (('data_set', 'project'),) when i want to change field project_data_set in Authors model from foreign key field to many to many field I must delete a unique_together, cause it can't be on many to many field. Then my model should be like: class Authors(models.Model): project_data_set = models.ManyToManyField( ProjectDataSet, ) state = models.IntegerField() start_date = models.DateField() But when I want to do a migrations. python3 manage.py makemigrations python3 manage.py migrate I have error: ValueError: Found wrong number (0) of constraints for app_authors(project_data_set, state, start_date) The database is on production, so I can't delete previous initial migrations, and this error isn't depending on database, cause I delete it and error is still the same. My solve is to first delete unique_together, then do a makemigrations and then migrate. After that change the field from foreign key to many to many field, then do a makemigrations and then migrate. But in this way I have 2 migrations instead of one. I added attachment with this project, download it and then do makemigrations and then migrate to see this error.

**id 79**
Customizable management command formatters. Description With code like: class Command(BaseCommand): help = ''' Import a contract from tzkt. Example usage: ./manage.py tzkt_import 'Tezos Mainnet' KT1HTDtMBRCKoNHjfWEEvXneGQpCfPAt6BRe ''' Help output is: $ ./manage.py help tzkt_import usage: manage.py tzkt_import [-h] [--api API] [--version] [-v {0,1,2,3}] [--settings SETTINGS] [--pythonpath PYTHONPATH] [--traceback] [--no-color] [--force-color] [--skip-checks] blockchain target Import a contract from tzkt Example usage: ./manage.py tzkt_import 'Tezos Mainnet' KT1HTDtMBRCKoNHjfWEEvXneGQpCfPAt6BRe positional arguments: blockchain Name of the blockchain to import into target Id of the contract to import When that was expected: $ ./manage.py help tzkt_import usage: manage.py tzkt_import [-h] [--api API] [--version] [-v {0,1,2,3}] [--settings SETTINGS] [--pythonpath PYTHONPATH] [--traceback] [--no-color] [--force-color] [--skip-checks] blockchain target Import a contract from tzkt Example usage: ./manage.py tzkt_import 'Tezos Mainnet' KT1HTDtMBRCKoNHjfWEEvXneGQpCfPAt6BRe positional arguments: blockchain Name of the blockchain to import into target Id of the contract to import

**id 80**
Add an encoder parameter to django.utils.html.json_script(). Description I have a use case where I want to customize the JSON encoding of some values to output to the template layer. It looks like django.utils.html.json_script is a good utility for that, however the JSON encoder is hardcoded to DjangoJSONEncoder. I think it would be nice to be able to pass a custom encoder class. By the way, django.utils.html.json_script is not documented (only its template filter counterpart is), would it be a good thing to add to the docs?

**id 81**
check_for_template_tags_with_the_same_name with libraries in TEMPLATES Description I didn't explore this thoroughly, but I think there might be an issue with the check_for_template_tags_with_the_same_name when you add a template tag library into TEMPLATES['OPTIONS']['librairies']. I'm getting an error like: (templates.E003) 'my_tags' is used for multiple template tag modules: 'someapp.templatetags.my_tags', 'someapp.templatetags.my_tags'

**id 82**
QuerySet.only() after select_related() crash on proxy models. Description When I optimize a query using select_related() and only() methods from the proxy model I encounter an error: Windows 10; Python 3.10; Django 4.0.5 Traceback (most recent call last): File "D:\study\django_college\manage.py", line 22, in <module> main() File "D:\study\django_college\manage.py", line 18, in main execute_from_command_line(sys.argv) File "D:\Anaconda3\envs\django\lib\site-packages\django\core\management\__init__.py", line 446, in execute_from_command_line utility.execute() File "D:\Anaconda3\envs\django\lib\site-packages\django\core\management\__init__.py", line 440, in execute self.fetch_command(subcommand).run_from_argv(self.argv) File "D:\Anaconda3\envs\django\lib\site-packages\django\core\management\base.py", line 414, in run_from_argv self.execute(*args, **cmd_options) File "D:\Anaconda3\envs\django\lib\site-packages\django\core\management\base.py", line 460, in execute output = self.handle(*args, **options) File "D:\study\django_college\project\users\management\commands\test_proxy.py", line 9, in handle objs = list(AnotherModel.objects.select_related("custom").only("custom__name").all()) File "D:\Anaconda3\envs\django\lib\site-packages\django\db\models\query.py", line 302, in __len__ self._fetch_all() File "D:\Anaconda3\envs\django\lib\site-packages\django\db\models\query.py", line 1507, in _fetch_all self._result_cache = list(self._iterable_class(self)) File "D:\Anaconda3\envs\django\lib\site-packages\django\db\models\query.py", line 71, in __iter__ related_populators = get_related_populators(klass_info, select, db) File "D:\Anaconda3\envs\django\lib\site-packages\django\db\models\query.py", line 2268, in get_related_populators rel_cls = RelatedPopulator(rel_klass_info, select, db) File "D:\Anaconda3\envs\django\lib\site-packages\django\db\models\query.py", line 2243, in __init__ self.pk_idx = self.init_list.index(self.model_cls._meta.pk.attname) ValueError: 'id' is not in list Models: class CustomModel(models.Model): name = models.CharField(max_length=16) class ProxyCustomModel(CustomModel): class Meta: proxy = True class AnotherModel(models.Model): custom = models.Fore ... [truncated]


Return a JSON object with exactly 20 entries, for ids 63, 64, 65, 66, 67, 68, 69, 70, 71, 72, 73, 74, 75, 76, 77, 78, 79, 80, 81, 82. Nothing else.
