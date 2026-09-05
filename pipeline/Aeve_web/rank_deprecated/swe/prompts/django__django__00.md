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

**id 3**
Allow FilePathField path to accept a callable. Description I have a special case where I want to create a model containing the path to some local files on the server/dev machine. Seeing as the place where these files are stored is different on different machines I have the following: import os from django.conf import settings from django.db import models class LocalFiles(models.Model): name = models.CharField(max_length=255) file = models.FilePathField(path=os.path.join(settings.LOCAL_FILE_DIR, 'example_dir')) Now when running manage.py makemigrations it will resolve the path based on the machine it is being run on. Eg: /home/<username>/server_files/example_dir I had to manually change the migration to include the os.path.join() part to not break this when running the migration on production/other machine.

**id 4**
Incorrect removal of order_by clause created as multiline RawSQL Description Hi. The SQLCompiler is ripping off one of my "order by" clause, because he "thinks" the clause was already "seen" (in SQLCompiler.get_order_by()). I'm using expressions written as multiline RawSQLs, which are similar but not the same. The bug is located in SQLCompiler.get_order_by(), somewhere around line computing part of SQL query without ordering: without_ordering = self.ordering_parts.search(sql).group(1) The sql variable contains multiline sql. As a result, the self.ordering_parts regular expression is returning just a line containing ASC or DESC words. This line is added to seen set, and because my raw queries have identical last lines, only the first clasue is returing from SQLCompiler.get_order_by(). As a quick/temporal fix I can suggest making sql variable clean of newline characters, like this: sql_oneline = ' '.join(sql.split('\n')) without_ordering = self.ordering_parts.search(sql_oneline).group(1) Note: beware of unicode (Py2.x u'') and EOL dragons (\r). Example of my query: return MyModel.objects.all().order_by( RawSQL(''' case when status in ('accepted', 'verification') then 2 else 1 end''', []).desc(), RawSQL(''' case when status in ('accepted', 'verification') then (accepted_datetime, preferred_datetime) else null end''', []).asc(), RawSQL(''' case when status not in ('accepted', 'verification') then (accepted_datetime, preferred_datetime, created_at) else null end''', []).desc()) The ordering_parts.search is returing accordingly: ' then 2 else 1 end)' ' else null end' ' else null end' Second RawSQL with a else null end part is removed from query. The fun thing is that the issue can be solved by workaround by adding a space or any other char to the last line. So in case of RawSQL I can just say, that current implementation of avoiding duplicates in order by clause works only for special/rare cases (or does not work in all cases). The bug filed here is about wrong identification of duplicates (because it compares only last line of SQL passed to order by clause). Hope my notes will help you fixing the issue. Sorry for my english.

**id 5**
sqlmigrate wraps it's outpout in BEGIN/COMMIT even if the database doesn't support transactional DDL Description (last modified by Simon Charette) The migration executor only adds the outer BEGIN/COMMIT ​if the migration is atomic and ​the schema editor can rollback DDL but the current sqlmigrate logic only takes migration.atomic into consideration. The issue can be addressed by Changing sqlmigrate ​assignment of self.output_transaction to consider connection.features.can_rollback_ddl as well. Adding a test in tests/migrations/test_commands.py based on ​an existing test for non-atomic migrations that mocks connection.features.can_rollback_ddl to False instead of overdidding MIGRATION_MODULES to point to a non-atomic migration. I marked the ticket as easy picking because I included the above guidelines but feel free to uncheck it if you deem it inappropriate.

**id 6**
HttpResponse doesn't handle memoryview objects Description I am trying to write a BinaryField retrieved from the database into a HttpResponse. When the database is Sqlite this works correctly, but Postgresql returns the contents of the field as a memoryview object and it seems like current Django doesn't like this combination: from django.http import HttpResponse # String content response = HttpResponse("My Content") response.content # Out: b'My Content' # This is correct # Bytes content response = HttpResponse(b"My Content") response.content # Out: b'My Content' # This is also correct # memoryview content response = HttpResponse(memoryview(b"My Content")) response.content # Out: b'<memory at 0x7fcc47ab2648>' # This is not correct, I am expecting b'My Content'

**id 7**
delete() on instances of models without any dependencies doesn't clear PKs. Description Deleting any model with no dependencies not updates the PK on the model. It should be set to None after .delete() call. See Django.db.models.deletion:276-281. Should update the model line 280.

**id 8**
Migration auth.0011_update_proxy_permissions fails for models recreated as a proxy. Description (last modified by Mariusz Felisiak) I am trying to update my project to Django 2.2. When I launch python manage.py migrate, I get this error message when migration auth.0011_update_proxy_permissions is applying (full stacktrace is available ​here): django.db.utils.IntegrityError: duplicate key value violates unique constraint "idx_18141_auth_permission_content_type_id_01ab375a_uniq" DETAIL: Key (co.ntent_type_id, codename)=(12, add_agency) already exists. It looks like the migration is trying to re-create already existing entries in the auth_permission table. At first I though it cloud because we recently renamed a model. But after digging and deleting the entries associated with the renamed model from our database in the auth_permission table, the problem still occurs with other proxy models. I tried to update directly from 2.0.13 and 2.1.8. The issues appeared each time. I also deleted my venv and recreated it without an effect. I searched for a ticket about this on the bug tracker but found nothing. I also posted this on ​django-users and was asked to report this here.

**id 9**
Autoreloader with StatReloader doesn't track changes in manage.py. Description (last modified by Mariusz Felisiak) This is a bit convoluted, but here we go. Environment (OSX 10.11): $ python -V Python 3.6.2 $ pip -V pip 19.1.1 $ pip install Django==2.2.1 Steps to reproduce: Run a server python manage.py runserver Edit the manage.py file, e.g. add print(): def main(): print('sth') os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'ticket_30479.settings') ... Under 2.1.8 (and prior), this will trigger the auto-reloading mechanism. Under 2.2.1, it won't. As far as I can tell from the django.utils.autoreload log lines, it never sees the manage.py itself.

**id 10**
Auto-reloading with StatReloader very intermittently throws "ValueError: embedded null byte". Description Raising this mainly so that it's tracked, as I have no idea how to reproduce it, nor why it's happening. It ultimately looks like a problem with Pathlib, which wasn't used prior to 2.2. Stacktrace: Traceback (most recent call last): File "manage.py" ... execute_from_command_line(sys.argv) File "/Userz/kez/path/to/venv/lib/python3.6/site-packages/django/core/management/__init__.py", line 381, in execute_from_command_line utility.execute() File "/Userz/kez/path/to/venv/lib/python3.6/site-packages/django/core/management/__init__.py", line 375, in execute self.fetch_command(subcommand).run_from_argv(self.argv) File "/Userz/kez/path/to/venv/lib/python3.6/site-packages/django/core/management/base.py", line 323, in run_from_argv self.execute(*args, **cmd_options) File "/Userz/kez/path/to/venv/lib/python3.6/site-packages/django/core/management/commands/runserver.py", line 60, in execute super().execute(*args, **options) File "/Userz/kez/path/to/venv/lib/python3.6/site-packages/django/core/management/base.py", line 364, in execute output = self.handle(*args, **options) File "/Userz/kez/path/to/venv/lib/python3.6/site-packages/django/core/management/commands/runserver.py", line 95, in handle self.run(**options) File "/Userz/kez/path/to/venv/lib/python3.6/site-packages/django/core/management/commands/runserver.py", line 102, in run autoreload.run_with_reloader(self.inner_run, **options) File "/Userz/kez/path/to/venv/lib/python3.6/site-packages/django/utils/autoreload.py", line 577, in run_with_reloader start_django(reloader, main_func, *args, **kwargs) File "/Userz/kez/path/to/venv/lib/python3.6/site-packages/django/utils/autoreload.py", line 562, in start_django reloader.run(django_main_thread) File "/Userz/kez/path/to/venv/lib/python3.6/site-packages/django/utils/autoreload.py", line 280, in run self.run_loop() File "/Userz/kez/path/to/venv/lib/python3.6/site-packages/django/utils/autoreload.py", line 286, in run_loop next(ticker) File "/Userz/kez/path/to/venv/lib/python3.6/site-packages/django/utils/autoreload.py", line 326, in tick for filepath, mtime in self.snaps ... [truncated]

**id 11**
When DEBUG is True, raising Http404 in a path converter's to_python method does not result in a technical response Description This is the response I get (plain text): A server error occurred. Please contact the administrator. I understand a ValueError should be raised which tells the URL resolver "this path does not match, try next one" but Http404 is what came to my mind intuitively and the error message was not very helpful. One could also make a point that raising a Http404 should be valid way to tell the resolver "this is indeed the right path but the current parameter value does not match anything so stop what you are doing and let the handler return the 404 page (including a helpful error message when DEBUG is True instead of the default 'Django tried these URL patterns')". This would prove useful for example to implement a path converter that uses get_object_or_404.

**id 12**
Django throws error when different apps with different models have the same name table name. Description Error message: table_name: (models.E028) db_table 'table_name' is used by multiple models: base.ModelName, app2.ModelName. We have a Base app that points to a central database and that has its own tables. We then have multiple Apps that talk to their own databases. Some share the same table names. We have used this setup for a while, but after upgrading to Django 2.2 we're getting an error saying we're not allowed 2 apps, with 2 different models to have the same table names. Is this correct behavior? We've had to roll back to Django 2.0 for now.

**id 13**
Add check to ensure max_length fits longest choice. Description There is currently no check to ensure that Field.max_length is large enough to fit the longest value in Field.choices. This would be very helpful as often this mistake is not noticed until an attempt is made to save a record with those values that are too long.

**id 14**
Filtering on query result overrides GROUP BY of internal query Description from django.contrib.auth import models a = models.User.objects.filter(email__isnull=True).values('email').annotate(m=Max('id')).values('m') print(a.query) # good # SELECT MAX("auth_user"."id") AS "m" FROM "auth_user" WHERE "auth_user"."email" IS NULL GROUP BY "auth_user"."email" print(a[:1].query) # good # SELECT MAX("auth_user"."id") AS "m" FROM "auth_user" WHERE "auth_user"."email" IS NULL GROUP BY "auth_user"."email" LIMIT 1 b = models.User.objects.filter(id=a[:1]) print(b.query) # GROUP BY U0."id" should be GROUP BY U0."email" # SELECT ... FROM "auth_user" WHERE "auth_user"."id" = (SELECT U0."id" FROM "auth_user" U0 WHERE U0."email" IS NULL GROUP BY U0."id" LIMIT 1)

**id 15**
Migrations uses value of enum object instead of its name. Description (last modified by oasl) When using Enum object as a default value for a CharField, the generated migration file uses the value of the Enum object instead of the its name. This causes a problem when using Django translation on the value of the Enum object. The problem is that, when the Enum object value get translated to the users language, the old migration files raise an error stating that the Enum does not have the corresponding value. (because the Enum value is translated to another language) Example: Let say we have this code in models.py: from enum import Enum from django.utils.translation import gettext_lazy as _ from django.db import models class Status(Enum): GOOD = _('Good') # 'Good' will be translated BAD = _('Bad') # 'Bad' will be translated def __str__(self): return self.name class Item(models.Model): status = models.CharField(default=Status.GOOD, max_length=128) In the generated migration file, the code will be: ... ('status', models.CharField(default=Status('Good'), max_length=128)) ... After the translation, 'Good' will be translated to another word and it will not be part of the Status Enum class any more, so the migration file will raise the error on the previous line: ValueError: 'Good' is not a valid Status Shouldn't the code generated by the migration uses the name of the Status Enum 'GOOD', not the value of it, since it is changeable? It should be: ('status', models.CharField(default=Status['GOOD'], max_length=128)) This will be correct regardless of the translated word

**id 16**
django.utils.http.parse_http_date two digit year check is incorrect Description (last modified by Ad Timmering) RFC 850 does not mention this, but in RFC 7231 (and there's something similar in RFC 2822), there's the following quote: Recipients of a timestamp value in rfc850-date format, which uses a two-digit year, MUST interpret a timestamp that appears to be more than 50 years in the future as representing the most recent year in the past that had the same last two digits. Current logic is hard coded to consider 0-69 to be in 2000-2069, and 70-99 to be 1970-1999, instead of comparing versus the current year.

**id 17**
Prevent using __isnull lookup with non-boolean value. Description (last modified by Mariusz Felisiak) __isnull should not allow for non-boolean values. Using truthy/falsey doesn't promote INNER JOIN to an OUTER JOIN but works fine for a simple queries. Using non-boolean values is ​undocumented and untested. IMO we should raise an error for non-boolean values to avoid confusion and for consistency.

**id 18**
ForeignKey's to_field parameter gets the old field's name when renaming a PrimaryKey. Description Having these two models class ModelA(models.Model): field_wrong = models.CharField('field1', max_length=50, primary_key=True) # I'm a Primary key. class ModelB(models.Model): field_fk = models.ForeignKey(ModelA, blank=True, null=True, on_delete=models.CASCADE) ... migrations applyed ... the ModelA.field_wrong field has been renamed ... and Django recognizes the "renaming" # Primary key renamed class ModelA(models.Model): field_fixed = models.CharField('field1', max_length=50, primary_key=True) # I'm a Primary key. Attempts to to_field parameter. The to_field points to the old_name (field_typo) and not to the new one ("field_fixed") class Migration(migrations.Migration): dependencies = [ ('app1', '0001_initial'), ] operations = [ migrations.RenameField( model_name='modela', old_name='field_wrong', new_name='field_fixed', ), migrations.AlterField( model_name='modelb', name='modela', field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, to='app1.ModelB', to_field='field_wrong'), ), ]

**id 19**
Cannot override get_FOO_display() in Django 2.2+. Description I cannot override the get_FIELD_display function on models since version 2.2. It works in version 2.1. Example: class FooBar(models.Model): foo_bar = models.CharField(_("foo"), choices=[(1, 'foo'), (2, 'bar')]) def __str__(self): return self.get_foo_bar_display() # This returns 'foo' or 'bar' in 2.2, but 'something' in 2.1 def get_foo_bar_display(self): return "something" What I expect is that I should be able to override this function.

**id 20**
admin_views.test_multidb fails with persistent test SQLite database. Description (last modified by Mariusz Felisiak) I've tried using persistent SQLite databases for the tests (to make use of --keepdb), but at least some test fails with: sqlite3.OperationalError: database is locked This is not an issue when only using TEST["NAME"] with "default" (which is good enough in terms of performance). diff --git i/tests/test_sqlite.py w/tests/test_sqlite.py index f1b65f7d01..9ce4e32e14 100644 --- i/tests/test_sqlite.py +++ w/tests/test_sqlite.py @@ -15,9 +15,15 @@ DATABASES = { 'default': { 'ENGINE': 'django.db.backends.sqlite3', + 'TEST': { + 'NAME': 'test_default.sqlite3' + }, }, 'other': { 'ENGINE': 'django.db.backends.sqlite3', + 'TEST': { + 'NAME': 'test_other.sqlite3' + }, } } % tests/runtests.py admin_views.test_multidb -v 3 --keepdb --parallel 1 … Operations to perform: Synchronize unmigrated apps: admin_views, auth, contenttypes, messages, sessions, staticfiles Apply all migrations: admin, sites Running pre-migrate handlers for application contenttypes Running pre-migrate handlers for application auth Running pre-migrate handlers for application sites Running pre-migrate handlers for application sessions Running pre-migrate handlers for application admin Running pre-migrate handlers for application admin_views Synchronizing apps without migrations: Creating tables... Running deferred SQL... Running migrations: No migrations to apply. Running post-migrate handlers for application contenttypes Running post-migrate handlers for application auth Running post-migrate handlers for application sites Running post-migrate handlers for application sessions Running post-migrate handlers for application admin Running post-migrate handlers for application admin_views System check identified no issues (0 silenced). ERROR ====================================================================== ERROR: setUpClass (admin_views.test_multidb.MultiDatabaseTests) ---------------------------------------------------------------------- Traceback (most recent call last): File "…/Vcs/django/django/db/backends/utils.py", line 84, in _execute return self.cursor.execute(sql, params) File "…/Vc ... [truncated]

**id 21**
makemigrations produces incorrect path for inner classes Description When you define a subclass from django.db.models.Field as an inner class of some other class, and use this field inside a django.db.models.Model class, then when you run manage.py makemigrations, a migrations file is created which refers to the inner class as if it were a top-level class of the module it is in. To reproduce, create the following as your model: class Outer(object): class Inner(models.CharField): pass class A(models.Model): field = Outer.Inner(max_length=20) After running manage.py makemigrations, the generated migrations file contains the following: migrations.CreateModel( name='A', fields=[ ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')), ('field', test1.models.Inner(max_length=20)), ], ), Note the test1.models.Inner, which should have been test1.models.Outer.Inner. The real life case involved an EnumField from django-enumfields, defined as an inner class of a Django Model class, similar to this: import enum from enumfields import Enum, EnumField class Thing(models.Model): @enum.unique class State(Enum): on = 'on' off = 'off' state = EnumField(enum=State) This results in the following migrations code: migrations.CreateModel( name='Thing', fields=[ ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')), ('state', enumfields.fields.EnumField(enum=test1.models.State, max_length=10)), ], ), This refers to test1.models.State, instead of to test1.models.Thing.State.

**id 22**
Optional URL params crash some view functions. Description My use case, running fine with Django until 2.2: URLConf: urlpatterns += [ ... re_path(r'^module/(?P<format>(html|json|xml))?/?$', views.modules, name='modules'), ] View: def modules(request, format='html'): ... return render(...) With Django 3.0, this is now producing an error: Traceback (most recent call last): File "/l10n/venv/lib/python3.6/site-packages/django/core/handlers/exception.py", line 34, in inner response = get_response(request) File "/l10n/venv/lib/python3.6/site-packages/django/core/handlers/base.py", line 115, in _get_response response = self.process_exception_by_middleware(e, request) File "/l10n/venv/lib/python3.6/site-packages/django/core/handlers/base.py", line 113, in _get_response response = wrapped_callback(request, *callback_args, **callback_kwargs) Exception Type: TypeError at /module/ Exception Value: modules() takes from 1 to 2 positional arguments but 3 were given


Return a JSON object with exactly 20 entries, for ids 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22. Nothing else.
