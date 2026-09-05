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

**id 83**
inspectdb should generate related_name on same relation links. Description Hi! After models generation with inspectdb command we have issue with relations to same enities module.Model.field1: (fields.E304) Reverse accessor for 'module.Model.field1' clashes with reverse accessor for 'module.Model.field2'. HINT: Add or change a related_name argument to the definition for 'module.Model.field1' or 'module.Model.field2'. * Maybe we can autogenerate related_name='attribute_name' to all fields in model if related Model was used for this table

**id 84**
dbshell additional parameters should be passed before dbname on PostgreSQL. Description psql expects all options to proceed the database name, if provided. So, if doing something like `./manage.py dbshell -- -c "select * from some_table;" one will get this: $ ./manage.py dbshell -- -c "select * from some_table;" psql: warning: extra command-line argument "-c" ignored psql: warning: extra command-line argument "select * from some_table;" ignored psql (10.21) Type "help" for help. some_database=> It appears the args list just need to be constructed in the proper order, leaving the database name for the end of the args list.

**id 85**
Support for serialization of combination of Enum flags. Description (last modified by Willem Van Onsem) If we work with a field: regex_flags = models.IntegerField(default=re.UNICODE | re.IGNORECASE) This is turned into a migration with: default=re.RegexFlag[None] This is due to the fact that the EnumSerializer aims to work with the .name of the item, but if there is no single item for the given value, then there is no such name. In that case, we can use enum._decompose to obtain a list of names, and create an expression to create the enum value by "ORing" the items together.

**id 86**
Rendering empty_form crashes when empty_permitted is passed to form_kwargs Description Issue When explicitly setting form_kwargs = {'empty_permitted':True} or form_kwargs = {'empty_permitted':False} , a KeyError occurs when rendering a template that uses a formset's empty_form. Expected Behavior empty_permitted is ignored for formset.empty_form since empty_permitted is irrelevant for empty_form, as empty_form is not meant to be used to pass data and therefore does not need to be validated. Steps to Reproduce # views.py from django.shortcuts import render from .models import MyModel def test_view(request): context = {} ff = modelformset_factory(MyModel, fields = ['a_field']) context['formset'] = ff( queryset = MyModel.objects.none(), form_kwargs = {'empty_permitted':True} # or form_kwargs = {'empty_permitted':False} ) return render(request, 'my_app/my_model_formset.html', context) # urls.py from django.urls import path, include from .views import test_view urlpatterns = [ path('test', test_view) ] # my_model_formset.html {% extends "my_app/base.html" %} {% block content %} <form id="my-form" method="post"> {% csrf_token %} {{ formset }} <input type="submit" value="Save"> </form> {{ formset.empty_form }} {% endblock %}

**id 87**
Fix numberformat.py "string index out of range" when null Description When: if str_number[0] == "-" encounters a number field that's null when formatting for the admin list_display this causes an IndexError: string index out of range I can attach the proposed fix here, or open a pull request on GitHub if you like?

**id 88**
Accessing UserAdmin via to_field leads to link to PasswordResetForm being broken (404) Description (last modified by Simon Kern) Accessing the UserAdmin via another model's Admin that has a reference to User (with to_field set, e.g., to_field="uuid") leads to the UserAdmin being accessed via an url that looks similar to this one: .../user/22222222-3333-4444-5555-666677778888/change/?_to_field=uuid However the underlying form looks like this: Code highlighting: class UserChangeForm(forms.ModelForm): password = ReadOnlyPasswordHashField( label=_("Password"), help_text=_( "Raw passwords are not stored, so there is no way to see this " "user’s password, but you can change the password using " '<a href="{}">this form</a>.' ), ) ... ... def __init__(self, *args, **kwargs): super().__init__(*args, **kwargs) password = self.fields.get("password") if password: password.help_text = password.help_text.format("../password/") ... ... This results in the link to the PasswordResetForm being wrong and thus ending up in a 404. If we drop the assumption that UserAdmin is always accessed via its pk, then we're good to go. It's as simple as replacing password.help_text = password.help_text.format("../password/") with password.help_text = password.help_text.format(f"../../{self.instance.pk}/password/") I've opened a pull request on GitHub for this Ticket, please see: ​PR

**id 89**
ModelForm fields with callable defaults don't correctly propagate default values Description When creating an object via the admin, if an inline contains an ArrayField in error, the validation will be bypassed (and the inline dismissed) if we submit the form a second time (without modification). go to /admin/my_app/thing/add/ type anything in plop submit -> it shows an error on the inline submit again -> no errors, plop become unfilled # models.py class Thing(models.Model): pass class RelatedModel(models.Model): thing = models.ForeignKey(Thing, on_delete=models.CASCADE) plop = ArrayField( models.CharField(max_length=42), default=list, ) # admin.py class RelatedModelForm(forms.ModelForm): def clean(self): raise ValidationError("whatever") class RelatedModelInline(admin.TabularInline): form = RelatedModelForm model = RelatedModel extra = 1 @admin.register(Thing) class ThingAdmin(admin.ModelAdmin): inlines = [ RelatedModelInline ] It seems related to the hidden input containing the initial value: <input type="hidden" name="initial-relatedmodel_set-0-plop" value="test" id="initial-relatedmodel_set-0-id_relatedmodel_set-0-plop"> I can fix the issue locally by forcing show_hidden_initial=False on the field (in the form init)

**id 90**
Sitemaps without items raise ValueError on callable lastmod. Description When sitemap contains not items, but supports returning lastmod for an item, it fails with a ValueError: Traceback (most recent call last): File "/usr/local/lib/python3.10/site-packages/django/core/handlers/exception.py", line 55, in inner response = get_response(request) File "/usr/local/lib/python3.10/site-packages/django/core/handlers/base.py", line 197, in _get_response response = wrapped_callback(request, *callback_args, **callback_kwargs) File "/usr/local/lib/python3.10/site-packages/django/utils/decorators.py", line 133, in _wrapped_view response = view_func(request, *args, **kwargs) File "/usr/local/lib/python3.10/site-packages/django/contrib/sitemaps/views.py", line 34, in inner response = func(request, *args, **kwargs) File "/usr/local/lib/python3.10/site-packages/django/contrib/sitemaps/views.py", line 76, in index site_lastmod = site.get_latest_lastmod() File "/usr/local/lib/python3.10/site-packages/django/contrib/sitemaps/__init__.py", line 170, in get_latest_lastmod return max([self.lastmod(item) for item in self.items()]) Exception Type: ValueError at /sitemap.xml Exception Value: max() arg is an empty sequence Something like this might be a solution: def get_latest_lastmod(self): if not hasattr(self, "lastmod"): return None if callable(self.lastmod): try: return max([self.lastmod(item) for item in self.items()]) - except TypeError: + except (TypeError, ValueError): return None else: return self.lastmod

**id 91**
FileBasedCache has_key is susceptible to race conditions Description (last modified by Marti Raudsepp) I received the exception from Django's cache framework: FileNotFoundError: [Errno 2] No such file or directory: '/app/var/cache/d729e4cf4ba88cba5a0f48e0396ec48a.djcache' [...] File "django/core/cache/backends/base.py", line 229, in get_or_set self.add(key, default, timeout=timeout, version=version) File "django/core/cache/backends/filebased.py", line 26, in add if self.has_key(key, version): File "django/core/cache/backends/filebased.py", line 94, in has_key with open(fname, "rb") as f: The code is: def has_key(self, key, version=None): fname = self._key_to_file(key, version) if os.path.exists(fname): with open(fname, "rb") as f: return not self._is_expired(f) return False Between the exists() check and open(), it's possible for the file to be deleted. In fact, the _is_expired() method itself deletes the file if it finds it to be expired. So if many threads race to read an expired cache at once, it's not that unlikely to hit this window.

**id 92**
migrate management command does not respect database parameter when adding Permissions. Description (last modified by Vasanth) When invoking migrate with a database parameter, the migration runs successfully. However, there seems to be a DB read request that runs after the migration. This call does not respect the db param and invokes the db router . When naming the db as a parameter, all DB calls in the context of the migrate command are expected to use the database specified. I came across this as I am currently using a thread-local variable to get the active DB with a custom DB router for a multi-tenant service . Minimal example Setup the custom middleware and custom DB Router as show below. Then run any DB migration. We see that "read {}" is being printed before the exception message. Ideally none of this code must be called as the DB was specified during management command. from threading import local from django.conf import settings local_state = local() class InvalidTenantException(Exception): pass class TenantSubdomainMiddleware: def __init__(self, get_response): self.get_response = get_response def __call__(self, request): ## Get Subdomain host = request.get_host().split(":")[0] local_state.subdomain = ( # We assume single level of subdomain : app.service.com # HOST_IP : used to for local dev. host if host in settings.HOST_IP else host.split(".")[0] ) response = self.get_response(request) return response class TenantDatabaseRouter: def _default_db(self): subdomain = getattr(local_state, "subdomain", None) if subdomain is not None and subdomain in settings.TENANT_MAP: db_name = settings.TENANT_MAP[local_state.subdomain] return db_name else: raise InvalidTenantException() def db_for_read(self, model, **hints): print("read", hints) return self._default_db() def db_for_write(self, model, **hints): print("write", hints) return self._default_db() def allow_relation(self, obj1, obj2, **hints): return None def allow_migrate(self, db, app_label, model_name=None, **hints): return None ## settings.py MIDDLEWARE = [ "utils.tenant_db_router.TenantSubdomainMiddleware", "django.middleware.security.SecurityMiddleware", ... ] TENANT_MAP = {"localhost":"default", "tenant ... [truncated]

**id 93**
Multi-level FilteredRelation with select_related() may set wrong related object. Description test case: # add to known_related_objects.tests.ExistingRelatedInstancesTests def test_wrong_select_related(self): with self.assertNumQueries(3): p = list(PoolStyle.objects.annotate( tournament_pool=FilteredRelation('pool__tournament__pool'), ).select_related('tournament_pool')) self.assertEqual(p[0].pool.tournament, p[0].tournament_pool.tournament) result: ====================================================================== FAIL: test_wrong_select_related (known_related_objects.tests.ExistingRelatedInstancesTests.test_wrong_select_related) ---------------------------------------------------------------------- Traceback (most recent call last): File "D:\Work\django\tests\known_related_objects\tests.py", line 171, in test_wrong_select_related self.assertEqual(p[0].pool.tournament, p[0].tournament_pool.tournament) AssertionError: <Tournament: Tournament object (1)> != <PoolStyle: PoolStyle object (1)> ----------------------------------------------------------------------

**id 94**
"show_save_as_new" in admin can add without this permission Description (last modified by Mariusz Felisiak) At "django/contrib/admin/templatetags/admin_modify.py" file, line 102, I think you must put one more verification for this tag: "and has_add_permission", because "save_as_new" is a add modification. I rewrite this for my project: "show_save_as_new": not is_popup and has_add_permission # This line that I put!!! and has_change_permission and change and save_as,

**id 95**
Migration optimizer does not reduce multiple AlterField Description Let's consider the following operations: operations = [ migrations.AddField( model_name="book", name="title", field=models.CharField(max_length=256, null=True), ), migrations.AlterField( model_name="book", name="title", field=models.CharField(max_length=128, null=True), ), migrations.AlterField( model_name="book", name="title", field=models.CharField(max_length=128, null=True, help_text="help"), ), migrations.AlterField( model_name="book", name="title", field=models.CharField(max_length=128, null=True, help_text="help", default=None), ), ] If I run the optimizer, I get only the AddField, as we could expect. However, if the AddField model is separated from the AlterField (e.g. because of a non-elidable migration, or inside a non-squashed migration), none of the AlterField are reduced: optimizer.optimize(operations[1:], "books") [<AlterField model_name='book', name='title', field=<django.db.models.fields.CharField>>, <AlterField model_name='book', name='title', field=<django.db.models.fields.CharField>>, <AlterField model_name='book', name='title', field=<django.db.models.fields.CharField>>] Indeed, the AlterField.reduce does not consider the the case where operation is also an AlterField. Is this behaviour intended? If so, could it be documented? Otherwise, would it make sense to add something like if isinstance(operation, AlterField) and self.is_same_field_operation( operation ): return [operation]

**id 96**
Error E108 does not cover some cases Description (last modified by Baha Sdtbekov) I have two models, Question and Choice. And if I write list_display = ["choice"] in QuestionAdmin, I get no errors. But when I visit /admin/polls/question/, the following trace is returned: Internal Server Error: /admin/polls/question/ Traceback (most recent call last): File "/some/path/django/contrib/admin/utils.py", line 334, in label_for_field field = _get_non_gfk_field(model._meta, name) File "/some/path/django/contrib/admin/utils.py", line 310, in _get_non_gfk_field raise FieldDoesNotExist() django.core.exceptions.FieldDoesNotExist During handling of the above exception, another exception occurred: Traceback (most recent call last): File "/some/path/django/core/handlers/exception.py", line 55, in inner response = get_response(request) File "/some/path/django/core/handlers/base.py", line 220, in _get_response response = response.render() File "/some/path/django/template/response.py", line 111, in render self.content = self.rendered_content File "/some/path/django/template/response.py", line 89, in rendered_content return template.render(context, self._request) File "/some/path/django/template/backends/django.py", line 61, in render return self.template.render(context) File "/some/path/django/template/base.py", line 175, in render return self._render(context) File "/some/path/django/template/base.py", line 167, in _render return self.nodelist.render(context) File "/some/path/django/template/base.py", line 1005, in render return SafeString("".join([node.render_annotated(context) for node in self])) File "/some/path/django/template/base.py", line 1005, in <listcomp> return SafeString("".join([node.render_annotated(context) for node in self])) File "/some/path/django/template/base.py", line 966, in render_annotated return self.render(context) File "/some/path/django/template/loader_tags.py", line 157, in render return compiled_parent._render(context) File "/some/path/django/template/base.py", line 167, in _render return self.nodelist.render(context) File "/some/path/django/template/base.py", line 1005, in render return SafeString("".join([node.render_annotated(context) for node in  ... [truncated]

**id 97**
Squashing migrations with Meta.index_together -> indexes transition should remove deprecation warnings. Description Squashing migrations with Meta.index_together -> Meta.indexes transition should remove deprecation warnings. As far as I'm aware, it's a 4.2 release blocker because you cannot get rid of the index_together deprecation warnings without rewriting migrations, see comment.

**id 98**
Template filter `join` should not escape the joining string if `autoescape` is `off` Description Consider the following template code snippet: {% autoescape off %} {{ some_list|join:some_var }} {% endautoescape %} in this case, the items inside some_list will not be escaped (matching the expected behavior) but some_var will forcibly be escaped. From the docs for autoescape or join I don't think this is expected behavior. The following testcase illustrates what I think is a bug in the join filter (run inside the template_tests/filter_tests folder): from django.template.defaultfilters import escape from django.test import SimpleTestCase from ..utils import setup class RegressionTests(SimpleTestCase): @setup({"join01": '{{ some_list|join:some_var }}'}) def test_join01(self): some_list = ["<p>Hello World!</p>", "beta & me", "<script>Hi!</script>"] some_var = "<br/>" output = self.engine.render_to_string("join01", {"some_list": some_list, "some_var": some_var}) self.assertEqual(output, escape(some_var.join(some_list))) @setup({"join02": '{% autoescape off %}{{ some_list|join:some_var }}{% endautoescape %}'}) def test_join02(self): some_list = ["<p>Hello World!</p>", "beta & me", "<script>Hi!</script>"] some_var = "<br/>" output = self.engine.render_to_string("join02", {"some_list": some_list, "some_var": some_var}) self.assertEqual(output, some_var.join(some_list)) Result of this run in current main is: .F ====================================================================== FAIL: test_join02 (template_tests.filter_tests.test_regression.RegressionTests.test_join02) ---------------------------------------------------------------------- Traceback (most recent call last): File "/home/nessita/fellowship/django/django/test/utils.py", line 443, in inner return func(*args, **kwargs) ^^^^^^^^^^^^^^^^^^^^^ File "/home/nessita/fellowship/django/tests/template_tests/utils.py", line 58, in inner func(self) File "/home/nessita/fellowship/django/tests/template_tests/filter_tests/test_regression.py", line 21, in test_join02 self.assertEqual(output, some_var.join(some_list)) AssertionError: '<p>Hello World!</p>&lt;br/&gt;beta & me&lt;br/&gt;<script>Hi!</script>' != '<p>Hello World! ... [truncated]

**id 99**
QuerySet.only() doesn't work with select_related() on a reverse OneToOneField relation. Description On Django 4.2 calling only() with select_related() on a query using the reverse lookup for a OneToOne relation does not generate the correct query. All the fields from the related model are still included in the generated SQL. Sample models: class Main(models.Model): main_field_1 = models.CharField(blank=True, max_length=45) main_field_2 = models.CharField(blank=True, max_length=45) main_field_3 = models.CharField(blank=True, max_length=45) class Secondary(models.Model): main = models.OneToOneField(Main, primary_key=True, related_name='secondary', on_delete=models.CASCADE) secondary_field_1 = models.CharField(blank=True, max_length=45) secondary_field_2 = models.CharField(blank=True, max_length=45) secondary_field_3 = models.CharField(blank=True, max_length=45) Sample code: Main.objects.select_related('secondary').only('main_field_1', 'secondary__secondary_field_1') Generated query on Django 4.2.1: SELECT "bugtest_main"."id", "bugtest_main"."main_field_1", "bugtest_secondary"."main_id", "bugtest_secondary"."secondary_field_1", "bugtest_secondary"."secondary_field_2", "bugtest_secondary"."secondary_field_3" FROM "bugtest_main" LEFT OUTER JOIN "bugtest_secondary" ON ("bugtest_main"."id" = "bugtest_secondary"."main_id") Generated query on Django 4.1.9: SELECT "bugtest_main"."id", "bugtest_main"."main_field_1", "bugtest_secondary"."main_id", "bugtest_secondary"."secondary_field_1" FROM "bugtest_main" LEFT OUTER JOIN "bugtest_secondary" ON ("bugtest_main"."id" = "bugtest_secondary"."main_id")

**id 100**
Allow returning IDs in QuerySet.bulk_create() when updating conflicts. Description Currently, when using bulk_create with a conflict handling flag turned on (e.g. ignore_conflicts or update_conflicts), the primary keys are not set in the returned queryset, as documented in bulk_create. While I understand using ignore_conflicts can lead to PostgreSQL not returning the IDs when a row is ignored (see ​this SO thread), I don't understand why we don't return the IDs in the case of update_conflicts. For instance: MyModel.objects.bulk_create([MyModel(...)], update_conflicts=True, update_fields=[...], unique_fields=[...]) generates a query without a RETURNING my_model.id part: INSERT INTO "my_model" (...) VALUES (...) ON CONFLICT(...) DO UPDATE ... If I append the RETURNING my_model.id clause, the query is indeed valid and the ID is returned (checked with PostgreSQL). I investigated a bit and ​this in Django source is where the returning_fields gets removed. I believe we could discriminate the cases differently so as to keep those returning_fields in the case of update_conflicts. This would be highly helpful when using bulk_create as a bulk upsert feature.

**id 101**
Class methods from nested classes cannot be used as Field.default. Description (last modified by Mariusz Felisiak) Given the following model: class Profile(models.Model): class Capability(models.TextChoices): BASIC = ("BASIC", "Basic") PROFESSIONAL = ("PROFESSIONAL", "Professional") @classmethod def default(cls) -> list[str]: return [cls.BASIC] capabilities = ArrayField( models.CharField(choices=Capability.choices, max_length=30, blank=True), null=True, default=Capability.default ) The resulting migration contained the following: # ... migrations.AddField( model_name='profile', name='capabilities', field=django.contrib.postgres.fields.ArrayField(base_field=models.CharField(blank=True, choices=[('BASIC', 'Basic'), ('PROFESSIONAL', 'Professional')], max_length=30), default=appname.models.Capability.default, null=True, size=None), ), # ... As you can see, migrations.AddField is passed as argument "default" a wrong value "appname.models.Capability.default", which leads to an error when trying to migrate. The right value should be "appname.models.Profile.Capability.default".


Return a JSON object with exactly 19 entries, for ids 83, 84, 85, 86, 87, 88, 89, 90, 91, 92, 93, 94, 95, 96, 97, 98, 99, 100, 101. Nothing else.
