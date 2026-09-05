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

**id 43**
Changing user's email could invalidate password reset tokens Description Sequence: Have account with email address foo@… Password reset request for that email (unused) foo@… account changes their email address Password reset email is used The password reset email's token should be rejected at that point, but in fact it is allowed. The fix is to add the user's email address into ​PasswordResetTokenGenerator._make_hash_value() Nothing forces a user to even have an email as per AbstractBaseUser. Perhaps the token generation method could be factored out onto the model, ala get_session_auth_hash().

**id 44**
Upgrading 2.2>3.0 causes named tuples used as arguments to __range to error. Description I noticed this while upgrading a project from 2.2 to 3.0. This project passes named 2-tuples as arguments to range queryset filters. This works fine on 2.2. On 3.0 it causes the following error: TypeError: __new__() missing 1 required positional argument: 'far'. This happens because django.db.models.sql.query.Query.resolve_lookup_value goes into the tuple elements to resolve lookups and then attempts to reconstitute the tuple with the resolved elements. When it attempts to construct the new tuple it preserves the type (the named tuple) but it passes a iterator to it's constructor. NamedTuples don't have the code path for copying an iterator, and so it errors on insufficient arguments. The fix is to * expand the contents of the iterator into the constructor.

**id 45**
ManagementUtility instantiates CommandParser without passing already-computed prog argument Description ManagementUtility ​goes to the trouble to parse the program name from the argv it's passed rather than from sys.argv: def __init__(self, argv=None): self.argv = argv or sys.argv[:] self.prog_name = os.path.basename(self.argv[0]) if self.prog_name == '__main__.py': self.prog_name = 'python -m django' But then when it needs to parse --pythonpath and --settings, it ​uses the program name from sys.argv: parser = CommandParser(usage='%(prog)s subcommand [options] [args]', add_help=False, allow_abbrev=False) Above "%(prog)s" ​refers to sys.argv[0]. Instead, it should refer to self.prog_name. This can fixed as follows: parser = CommandParser( prog=self.prog_name, usage='%(prog)s subcommand [options] [args]', add_help=False, allow_abbrev=False) I'm aware that execute_from_command_line is a private API, but it'd be really convenient for me if it worked properly in my weird embedded environment where sys.argv[0] is ​incorrectly None. If passing my own argv to execute_from_command_line avoided all the ensuing exceptions, I wouldn't have to modify sys.argv[0] globally as I'm doing in the meantime.

**id 46**
shell command crashes when passing (with -c) the python code with functions. Description The examples below use Python 3.7 and Django 2.2.16, but I checked that the code is the same on master and works the same in Python 3.8. Here's how ​python -c works: $ python -c <<EOF " import django def f(): print(django.__version__) f()" EOF 2.2.16 Here's how ​python -m django shell -c works (paths shortened for clarify): $ python -m django shell -c <<EOF " import django def f(): print(django.__version__) f()" EOF Traceback (most recent call last): File "{sys.base_prefix}/lib/python3.7/runpy.py", line 193, in _run_module_as_main "__main__", mod_spec) File "{sys.base_prefix}/lib/python3.7/runpy.py", line 85, in _run_code exec(code, run_globals) File "{sys.prefix}/lib/python3.7/site-packages/django/__main__.py", line 9, in <module> management.execute_from_command_line() File "{sys.prefix}/lib/python3.7/site-packages/django/core/management/__init__.py", line 381, in execute_from_command_line utility.execute() File "{sys.prefix}/lib/python3.7/site-packages/django/core/management/__init__.py", line 375, in execute self.fetch_command(subcommand).run_from_argv(self.argv) File "{sys.prefix}/lib/python3.7/site-packages/django/core/management/base.py", line 323, in run_from_argv self.execute(*args, **cmd_options) File "{sys.prefix}/lib/python3.7/site-packages/django/core/management/base.py", line 364, in execute output = self.handle(*args, **options) File "{sys.prefix}/lib/python3.7/site-packages/django/core/management/commands/shell.py", line 86, in handle exec(options['command']) File "<string>", line 5, in <module> File "<string>", line 4, in f NameError: name 'django' is not defined The problem is in the ​usage of ​exec: def handle(self, **options): # Execute the command and exit. if options['command']: exec(options['command']) return # Execute stdin if it has anything to read and exit. # Not supported on Windows due to select.select() limitations. if sys.platform != 'win32' and not sys.stdin.isatty() and select.select([sys.stdin], [], [], 0)[0]: exec(sys.stdin.read()) return exec should be passed a dictionary containing a minimal set of globals. This can be done by just passing ... [truncated]

**id 47**
Use Admin Inline verbose_name as default for Inline verbose_name_plural Description Django allows specification of a verbose_name and a verbose_name_plural for Inline classes in admin views. However, verbose_name_plural for an Inline is not currently based on a specified verbose_name. Instead, it continues to be based on the model name, or an a verbose_name specified in the model's Meta class. This was confusing to me initially (I didn't understand why I had to specify both name forms for an Inline if I wanted to overrule the default name), and seems inconsistent with the approach for a model's Meta class (which does automatically base the plural form on a specified verbose_name). I propose that verbose_name_plural for an Inline class should by default be based on the verbose_name for an Inline if that is specified. I have written a patch to implement this, including tests. Would be happy to submit that.

**id 48**
Log exceptions handled in Signal.send_robust() Description As pointed out by ​Haki Benita on Twitter, by default Signal.send_robust() doesn't have any log messages for exceptions raised in receivers. Since Django logs exceptions in other similar situations, such as missing template variables, I think it would be worth adding a logger.exception() call in the except clause of send_robust() . Users would then see such exceptions in their error handling tools, e.g. Sentry, and be able to figure out what action to take from there. Ultimately any *expected* exception should be caught with a try in the receiver function.

**id 49**
models.W042 is raised on inherited manually specified primary key. Description I have models which inherit from other models, and they should inherit the primary key. This works fine with Django 3.1. However, if I install Django 3.2 alpha, when I run make_migrations I get the following error messages: System check identified some issues: WARNINGS: accounts.ReservedUsername: (models.W042) Auto-created primary key used when not defining a primary key type, by default 'django.db.models.AutoField'. HINT: Configure the DEFAULT_AUTO_FIELD setting or the SpeedyCoreAccountsConfig.default_auto_field attribute to point to a subclass of AutoField, e.g. 'django.db.models.BigAutoField'. accounts.User: (models.W042) Auto-created primary key used when not defining a primary key type, by default 'django.db.models.AutoField'. HINT: Configure the DEFAULT_AUTO_FIELD setting or the SpeedyCoreAccountsConfig.default_auto_field attribute to point to a subclass of AutoField, e.g. 'django.db.models.BigAutoField'. blocks.Block: (models.W042) Auto-created primary key used when not defining a primary key type, by default 'django.db.models.AutoField'. HINT: Configure the DEFAULT_AUTO_FIELD setting or the AppConfig.default_auto_field attribute to point to a subclass of AutoField, e.g. 'django.db.models.BigAutoField'. contact_by_form.Feedback: (models.W042) Auto-created primary key used when not defining a primary key type, by default 'django.db.models.AutoField'. HINT: Configure the DEFAULT_AUTO_FIELD setting or the SpeedyCoreContactByFormConfig.default_auto_field attribute to point to a subclass of AutoField, e.g. 'django.db.models.BigAutoField'. core_messages.ReadMark: (models.W042) Auto-created primary key used when not defining a primary key type, by default 'django.db.models.AutoField'. HINT: Configure the DEFAULT_AUTO_FIELD setting or the SpeedyCoreMessagesConfig.default_auto_field attribute to point to a subclass of AutoField, e.g. 'django.db.models.BigAutoField'. friendship.Block: (models.W042) Auto-created primary key used when not defining a primary key type, by default 'django.db.models.AutoField'. HINT: Configure the DEFAULT_AUTO_FIELD setting or the AppConfig.default_auto_field  ... [truncated]

**id 50**
ModelChoiceField does not provide value of invalid choice when raising ValidationError Description (last modified by Aaron Wiegel) Compared with ChoiceField and others, ModelChoiceField does not show the value of the invalid choice when raising a validation error. Passing in parameters with the invalid value and modifying the default error message for the code invalid_choice should fix this. From source code: class ModelMultipleChoiceField(ModelChoiceField): """A MultipleChoiceField whose choices are a model QuerySet.""" widget = SelectMultiple hidden_widget = MultipleHiddenInput default_error_messages = { 'invalid_list': _('Enter a list of values.'), 'invalid_choice': _('Select a valid choice. %(value)s is not one of the' ' available choices.'), 'invalid_pk_value': _('“%(pk)s” is not a valid value.') } ... class ModelChoiceField(ChoiceField): """A ChoiceField whose choices are a model QuerySet.""" # This class is a subclass of ChoiceField for purity, but it doesn't # actually use any of ChoiceField's implementation. default_error_messages = { 'invalid_choice': _('Select a valid choice. That choice is not one of' ' the available choices.'), } ...

**id 51**
Saving parent object after setting on child leads to data loss for parents with non-numeric primary key. Description (last modified by Charlie DeTar) Given a model with a foreign key relation to another model that has a non-auto CharField as its primary key: class Product(models.Model): sku = models.CharField(primary_key=True, max_length=50) class Order(models.Model): product = models.ForeignKey(Product, on_delete=models.CASCADE) If the relation is initialized on the parent with an empty instance that does not yet specify its primary key, and the primary key is subsequently defined, the parent does not "see" the primary key's change: with transaction.atomic(): order = Order() order.product = Product() order.product.sku = "foo" order.product.save() order.save() assert Order.objects.filter(product_id="").exists() # Succeeds, but shouldn't assert Order.objects.filter(product=order.product).exists() # Fails Instead of product_id being populated with product.sku, it is set to emptystring. The foreign key constraint which would enforce the existence of a product with sku="" is deferred until the transaction commits. The transaction does correctly fail on commit with a ForeignKeyViolation due to the non-existence of a product with emptystring as its primary key. On the other hand, if the related unsaved instance is initialized with its primary key before assignment to the parent, it is persisted correctly: with transaction.atomic(): order = Order() order.product = Product(sku="foo") order.product.save() order.save() assert Order.objects.filter(product=order.product).exists() # succeeds Committing the transaction also succeeds. This may have something to do with how the Order.product_id field is handled at assignment, together with something about handling fetching of auto vs non-auto primary keys from the related instance.

**id 52**
"TypeError: cannot pickle" when applying | operator to a Q object Description (last modified by Daniel Izquierdo) Using a reference to a non-pickleable type of object such as dict_keys in a Q object makes the | operator fail: >>> from django.db.models import Q >>> Q(x__in={}.keys()) <Q: (AND: ('x__in', dict_keys([])))> >>> Q() | Q(x__in={}.keys()) Traceback (most recent call last): ... TypeError: cannot pickle 'dict_keys' object Even though this particular example could be solved by doing Q() | Q(x__in={}) it still feels like using .keys() should work. I can work on a patch if there's agreement that this should not crash.

**id 53**
Q(...) & Exists(...) raises a TypeError Description Exists(...) & Q(...) works, but Q(...) & Exists(...) raise a TypeError Here's a minimal example: In [3]: Exists(Product.objects.all()) & Q() Out[3]: <Q: (AND: <django.db.models.expressions.Exists object at 0x7fc18dd0ed90>, (AND: ))> In [4]: Q() & Exists(Product.objects.all()) --------------------------------------------------------------------------- TypeError Traceback (most recent call last) <ipython-input-4-21d3dea0fcb9> in <module> ----> 1 Q() & Exists(Product.objects.all()) ~/Code/venv/ecom/lib/python3.8/site-packages/django/db/models/query_utils.py in __and__(self, other) 90 91 def __and__(self, other): ---> 92 return self._combine(other, self.AND) 93 94 def __invert__(self): ~/Code/venv/ecom/lib/python3.8/site-packages/django/db/models/query_utils.py in _combine(self, other, conn) 71 def _combine(self, other, conn): 72 if not isinstance(other, Q): ---> 73 raise TypeError(other) 74 75 # If the other Q() is empty, ignore it and just use `self`. TypeError: <django.db.models.expressions.Exists object at 0x7fc18dd21400> The & (and |) operators should be commutative on Q-Exists pairs, but it's not I think there's a missing definition of __rand__ somewhere.

**id 54**
ResolverMatch.__repr__() doesn't handle functools.partial() nicely. Description (last modified by Nick Pope) When a partial function is passed as the view, the __repr__ shows the func argument as functools.partial which isn't very helpful, especially as it doesn't reveal the underlying function or arguments provided. Because a partial function also has arguments provided up front, we need to handle those specially so that they are accessible in __repr__. ISTM that we can simply unwrap functools.partial objects in ResolverMatch.__init__().

**id 55**
DEFAULT_AUTO_FIELD subclass check fails for subclasses of BigAutoField and SmallAutoField. Description Set DEFAULT_AUTO_FIELD = "example.core.models.MyBigAutoField" , with contents of example.core.models: from django.db import models class MyBigAutoField(models.BigAutoField): pass class MyModel(models.Model): pass Django then crashes with: Traceback (most recent call last): File "/..././manage.py", line 21, in <module> main() File "/..././manage.py", line 17, in main execute_from_command_line(sys.argv) File "/.../venv/lib/python3.9/site-packages/django/core/management/__init__.py", line 419, in execute_from_command_line utility.execute() File "/.../venv/lib/python3.9/site-packages/django/core/management/__init__.py", line 395, in execute django.setup() File "/.../venv/lib/python3.9/site-packages/django/__init__.py", line 24, in setup apps.populate(settings.INSTALLED_APPS) File "/.../venv/lib/python3.9/site-packages/django/apps/registry.py", line 114, in populate app_config.import_models() File "/.../venv/lib/python3.9/site-packages/django/apps/config.py", line 301, in import_models self.models_module = import_module(models_module_name) File "/Users/chainz/.pyenv/versions/3.9.1/lib/python3.9/importlib/__init__.py", line 127, in import_module return _bootstrap._gcd_import(name[level:], package, level) File "<frozen importlib._bootstrap>", line 1030, in _gcd_import File "<frozen importlib._bootstrap>", line 1007, in _find_and_load File "<frozen importlib._bootstrap>", line 986, in _find_and_load_unlocked File "<frozen importlib._bootstrap>", line 680, in _load_unlocked File "<frozen importlib._bootstrap_external>", line 790, in exec_module File "<frozen importlib._bootstrap>", line 228, in _call_with_frames_removed File "/.../example/core/models.py", line 8, in <module> class MyModel(models.Model): File "/.../venv/lib/python3.9/site-packages/django/db/models/base.py", line 320, in __new__ new_class._prepare() File "/.../venv/lib/python3.9/site-packages/django/db/models/base.py", line 333, in _prepare opts._prepare(cls) File "/.../venv/lib/python3.9/site-packages/django/db/models/options.py", line 285, in _prepare pk_class = self._get_default_pk_class() File "/.../v ... [truncated]

**id 56**
django-admin startapp with trailing slash in directory name results in error Description Bash tab-completion appends trailing slashes to directory names. django-admin startapp name directory/ results in the error: CommandError: '' is not a valid app directory. Please make sure the directory is a valid identifier. The error is caused by ​line 77 of django/core/management/templates.py by calling basename() on the path with no consideration for a trailing slash: self.validate_name(os.path.basename(target), 'directory') Removing potential trailing slashes would solve the problem: self.validate_name(os.path.basename(target.rstrip(os.sep)), 'directory')

**id 57**
BoundWidget.id_for_label ignores id set by ChoiceWidget.options Description If you look at the implementation of BoundField.subwidgets class BoundField: ... def subwidgets(self): id_ = self.field.widget.attrs.get('id') or self.auto_id attrs = {'id': id_} if id_ else {} attrs = self.build_widget_attrs(attrs) return [ BoundWidget(self.field.widget, widget, self.form.renderer) for widget in self.field.widget.subwidgets(self.html_name, self.value(), attrs=attrs) ] one sees that self.field.widget.subwidgets(self.html_name, self.value(), attrs=attrs) returns a dict and assigns it to widget. Now widget['attrs']['id'] contains the "id" we would like to use when rendering the label of our CheckboxSelectMultiple. However BoundWidget.id_for_label() is implemented as class BoundWidget: ... def id_for_label(self): return 'id_%s_%s' % (self.data['name'], self.data['index']) ignoring the id available through self.data['attrs']['id']. This re-implementation for rendering the "id" is confusing and presumably not intended. Nobody has probably realized that so far, because rarely the auto_id-argument is overridden when initializing a form. If however we do, one would assume that the method BoundWidget.id_for_label renders that string as specified through the auto_id format-string. By changing the code from above to class BoundWidget: ... def id_for_label(self): return self.data['attrs']['id'] that function behaves as expected. Please note that this error only occurs when rendering the subwidgets of a widget of type CheckboxSelectMultiple. This has nothing to do with the method BoundField.id_for_label().

**id 58**
Missing import statement in generated migration (NameError: name 'models' is not defined) Description I found a bug in Django's latest release: 3.2.4. Given the following contents of models.py: from django.db import models class MyField(models.TextField): pass class MyBaseModel(models.Model): class Meta: abstract = True class MyMixin: pass class MyModel(MyMixin, MyBaseModel): name = MyField(primary_key=True) The makemigrations command will generate the following migration file: # Generated by Django 3.2.4 on 2021-06-30 19:13 import app.models from django.db import migrations class Migration(migrations.Migration): initial = True dependencies = [ ] operations = [ migrations.CreateModel( name='MyModel', fields=[ ('name', app.models.MyField(primary_key=True, serialize=False)), ], options={ 'abstract': False, }, bases=(app.models.MyMixin, models.Model), ), ] Which will then fail with the following error: File "/home/jj/django_example/app/migrations/0001_initial.py", line 7, in <module> class Migration(migrations.Migration): File "/home/jj/django_example/app/migrations/0001_initial.py", line 23, in Migration bases=(app.models.MyMixin, models.Model), NameError: name 'models' is not defined Expected behavior: Django generates a migration file that is valid Python. Actual behavior: Django generates a migration file that is missing an import statement. I think this is a bug of the module django.db.migrations.writer, but I'm not sure. I will be happy to assist with debugging. Thanks for your attention, Jaap Joris

**id 59**
Add `nonform` CSS class for non form errors in FormSets Description (last modified by Ties Jan Hefting) Forms add the nonfield CSS class for non field errors in ErrorList instances. This is documented in a section on ​rendering form error messages. Similarly, in FormSets I'd expect to see the nonform CSS class added for non form errors. This would allow a custom ErrorList to make a distinction in form field errors, non field errors (forms) and non form errors (FormSets) when rendering error messages. Therefore I'd suggest to add this nonform CSS class and document it for developers to use.

**id 60**
QuerySet.defer() doesn't clear deferred field when chaining with only(). Description Considering a simple Company model with four fields: id, name, trade_number and country. If we evaluate a queryset containing a .defer() following a .only(), the generated sql query selects unexpected fields. For example: Company.objects.only("name").defer("name") loads all the fields with the following query: SELECT "company"."id", "company"."name", "company"."trade_number", "company"."country" FROM "company" and Company.objects.only("name").defer("name").defer("country") also loads all the fields with the same query: SELECT "company"."id", "company"."name", "company"."trade_number", "company"."country" FROM "company" In those two cases, i would expect the sql query to be: SELECT "company"."id" FROM "company" In the following example, we get the expected behavior: Company.objects.only("name", "country").defer("name") only loads "id" and "country" fields with the following query: SELECT "company"."id", "company"."country" FROM "company"

**id 61**
Missing call `make_hashable` on `through_fields` in `ManyToManyRel` Description In 3.2 identity property has been added to all ForeignObjectRel to make it possible to compare them. A hash is derived from said identity and it's possible because identity is a tuple. To make limit_choices_to hashable (one of this tuple elements), ​there's a call to make_hashable. It happens that through_fields can be a list. In such case, this make_hashable call is missing in ​ManyToManyRel. For some reason it only fails on checking proxy model. I think proxy models have 29 checks and normal ones 24, hence the issue, but that's just a guess. Minimal repro: class Parent(models.Model): name = models.CharField(max_length=256) class ProxyParent(Parent): class Meta: proxy = True class Child(models.Model): parent = models.ForeignKey(Parent, on_delete=models.CASCADE) many_to_many_field = models.ManyToManyField( to=Parent, through="ManyToManyModel", through_fields=['child', 'parent'], related_name="something" ) class ManyToManyModel(models.Model): parent = models.ForeignKey(Parent, on_delete=models.CASCADE, related_name='+') child = models.ForeignKey(Child, on_delete=models.CASCADE, related_name='+') second_child = models.ForeignKey(Child, on_delete=models.CASCADE, null=True, default=None) Which will result in File "manage.py", line 23, in <module> main() File "manage.py", line 19, in main execute_from_command_line(sys.argv) File "/home/tom/PycharmProjects/broken_m2m_project/venv/lib/python3.8/site-packages/django/core/management/__init__.py", line 419, in execute_from_command_line utility.execute() File "/home/tom/PycharmProjects/broken_m2m_project/venv/lib/python3.8/site-packages/django/core/management/__init__.py", line 413, in execute self.fetch_command(subcommand).run_from_argv(self.argv) File "/home/tom/PycharmProjects/broken_m2m_project/venv/lib/python3.8/site-packages/django/core/management/base.py", line 354, in run_from_argv self.execute(*args, **cmd_options) File "/home/tom/PycharmProjects/broken_m2m_project/venv/lib/python3.8/site-packages/django/core/management/base.py", line 393, in execute self.check() File "/home/tom/PycharmProjects/broken_m2m_project/venv/lib/python3.8/sit ... [truncated]

**id 62**
Prevent developers from defining a related_name on symmetrical ManyToManyFields Description In ManyToManyField, if the symmetrical argument is passed, or if it's a self-referential ManyToMany relationship, the related field on the target model is not created. However, if a developer passes in the related_name not understanding this fact, they may be confused until they find the information about symmetrical relationship. Thus, it is proposed to raise an error when the user defines a ManyToManyField in this condition.


Return a JSON object with exactly 20 entries, for ids 43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 60, 61, 62. Nothing else.
