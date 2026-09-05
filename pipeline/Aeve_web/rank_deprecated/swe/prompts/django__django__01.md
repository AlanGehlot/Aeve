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

**id 23**
Model.get_FOO_display() does not work correctly with inherited choices. Description (last modified by Mariusz Felisiak) Given a base model with choices A containing 3 tuples Child Model inherits the base model overrides the choices A and adds 2 more tuples get_foo_display does not work correctly for the new tuples added Example: class A(models.Model): foo_choice = [("A","output1"),("B","output2")] field_foo = models.CharField(max_length=254,choices=foo_choice) class Meta: abstract = True class B(A): foo_choice = [("A","output1"),("B","output2"),("C","output3")] field_foo = models.CharField(max_length=254,choices=foo_choice) Upon invoking get_field_foo_display() on instance of B , For value "A" and "B" the output works correctly i.e. returns "output1" / "output2" but for value "C" the method returns "C" and not "output3" which is the expected behaviour

**id 24**
translation.E004 shouldn't be raised on sublanguages when a base language is available. Description According to Django documentation: If a base language is available but the sublanguage specified is not, Django uses the base language. For example, if a user specifies de-at (Austrian German) but Django only has de available, Django uses de. However, when using Django 3.0.2, if my settings.py has LANGUAGE_CODE = "de-at" I get this error message: SystemCheckError: System check identified some issues: ERRORS: ?: (translation.E004) You have provided a value for the LANGUAGE_CODE setting that is not in the LANGUAGES setting. If using LANGUAGE_CODE = "es-ar" Django works fine (es-ar is one of the translations provided out of the box).

**id 25**
JSONField are not properly displayed in admin when they are readonly. Description JSONField values are displayed as dict when readonly in the admin. For example, {"foo": "bar"} would be displayed as {'foo': 'bar'}, which is not valid JSON. I believe the fix would be to add a special case in django.contrib.admin.utils.display_for_field to call the prepare_value of the JSONField (not calling json.dumps directly to take care of the InvalidJSONInput case).

**id 26**
`TransactionTestCase.serialized_rollback` fails to restore objects due to ordering constraints Description I hit this problem in a fairly complex projet and haven't had the time to write a minimal reproduction case. I think it can be understood just by inspecting the code so I'm going to describe it while I have it in mind. Setting serialized_rollback = True on a TransactionTestCase triggers ​rollback emulation. In practice, for each database: BaseDatabaseCreation.create_test_db calls connection._test_serialized_contents = connection.creation.serialize_db_to_string() TransactionTestCase._fixture_setup calls connection.creation.deserialize_db_from_string(connection._test_serialized_contents) (The actual code isn't written that way; it's equivalent but the symmetry is less visible.) serialize_db_to_string orders models with serializers.sort_dependencies and serializes them. The sorting algorithm only deals with natural keys. It doesn't do anything to order models referenced by foreign keys before models containing said foreign keys. That wouldn't be possible in general because circular foreign keys are allowed. deserialize_db_from_string deserializes and saves models without wrapping in a transaction. This can result in integrity errors if an instance containing a foreign key is saved before the instance it references. I'm suggesting to fix it as follows: diff --git a/django/db/backends/base/creation.py b/django/db/backends/base/creation.py index bca8376..7bed2be 100644 --- a/django/db/backends/base/creation.py +++ b/django/db/backends/base/creation.py @@ -4,7 +4,7 @@ import time from django.apps import apps from django.conf import settings from django.core import serializers -from django.db import router +from django.db import router, transaction from django.utils.six import StringIO from django.utils.six.moves import input @@ -128,8 +128,9 @@ class BaseDatabaseCreation(object): the serialize_db_to_string method. """ data = StringIO(data) - for obj in serializers.deserialize("json", data, using=self.connection.alias): - obj.save() + with transaction.atomic(using=self.connection.alias): + for obj in serializers.deserialize("json", data, using=self.connection.alias ... [truncated]

**id 27**
Inherited model doesn't correctly order by "-pk" when specified on Parent.Meta.ordering Description Given the following model definition: from django.db import models class Parent(models.Model): class Meta: ordering = ["-pk"] class Child(Parent): pass Querying the Child class results in the following: >>> print(Child.objects.all().query) SELECT "myapp_parent"."id", "myapp_child"."parent_ptr_id" FROM "myapp_child" INNER JOIN "myapp_parent" ON ("myapp_child"."parent_ptr_id" = "myapp_parent"."id") ORDER BY "myapp_parent"."id" ASC The query is ordered ASC but I expect the order to be DESC.

**id 28**
Wrong hint about recursive relationship. Description (last modified by Matheus Cunha Motta) When there's more than 2 ForeignKeys in an intermediary model of a m2m field and no through_fields have been set, Django will show an error with the following hint: hint=( 'If you want to create a recursive relationship, ' 'use ForeignKey("%s", symmetrical=False, through="%s").' But 'symmetrical' and 'through' are m2m keyword arguments, not ForeignKey. This was probably a small mistake where the developer thought ManyToManyField but typed ForeignKey instead. And the symmetrical=False is an outdated requirement to recursive relationships with intermediary model to self, not required since 3.0. I'll provide a PR with a proposed correction shortly after. Edit: fixed description.

**id 29**
Django 3.0: "GROUP BY" clauses error with tricky field annotation Description Let's pretend that we have next model structure with next model's relations: class A(models.Model): bs = models.ManyToManyField('B', related_name="a", through="AB") class B(models.Model): pass class AB(models.Model): a = models.ForeignKey(A, on_delete=models.CASCADE, related_name="ab_a") b = models.ForeignKey(B, on_delete=models.CASCADE, related_name="ab_b") status = models.IntegerField() class C(models.Model): a = models.ForeignKey( A, null=True, blank=True, on_delete=models.SET_NULL, related_name="c", verbose_name=_("a") ) status = models.IntegerField() Let's try to evaluate next query ab_query = AB.objects.filter(a=OuterRef("pk"), b=1) filter_conditions = Q(pk=1) | Q(ab_a__b=1) query = A.objects.\ filter(filter_conditions).\ annotate( status=Subquery(ab_query.values("status")), c_count=Count("c"), ) answer = query.values("status").annotate(total_count=Count("status")) print(answer.query) print(answer) On Django 3.0.4 we have an error django.db.utils.ProgrammingError: column reference "status" is ambiguous and query is next: SELECT (SELECT U0."status" FROM "test_app_ab" U0 WHERE (U0."a_id" = "test_app_a"."id" AND U0."b_id" = 1)) AS "status", COUNT((SELECT U0."status" FROM "test_app_ab" U0 WHERE (U0."a_id" = "test_app_a"."id" AND U0."b_id" = 1))) AS "total_count" FROM "test_app_a" LEFT OUTER JOIN "test_app_ab" ON ("test_app_a"."id" = "test_app_ab"."a_id") LEFT OUTER JOIN "test_app_c" ON ("test_app_a"."id" = "test_app_c"."a_id") WHERE ("test_app_a"."id" = 1 OR "test_app_ab"."b_id" = 1) GROUP BY "status" However, Django 2.2.11 processed this query properly with the next query: SELECT (SELECT U0."status" FROM "test_app_ab" U0 WHERE (U0."a_id" = ("test_app_a"."id") AND U0."b_id" = 1)) AS "status", COUNT((SELECT U0."status" FROM "test_app_ab" U0 WHERE (U0."a_id" = ("test_app_a"."id") AND U0."b_id" = 1))) AS "total_count" FROM "test_app_a" LEFT OUTER JOIN "test_app_ab" ON ("test_app_a"."id" = "test_app_ab"."a_id") LEFT OUTER JOIN "test_app_c" ON ("test_app_a"."id" = "test_app_c"."a_id") WHERE ("test_app_a"."id" = 1 OR "test_app_ab"."b_id" = 1) GROUP BY (SELECT U0."status" FROM "test_app_ab" ... [truncated]

**id 30**
Settings are cleaned insufficiently. Description Posting publicly after checking with the rest of the security team. I just ran into a case where django.views.debug.SafeExceptionReporterFilter.get_safe_settings() would return several un-cleansed values. Looking at cleanse_setting() I realized that we ​only take care of `dict`s but don't take other types of iterables into account but ​return them as-is. Example: In my settings.py I have this: MY_SETTING = { "foo": "value", "secret": "value", "token": "value", "something": [ {"foo": "value"}, {"secret": "value"}, {"token": "value"}, ], "else": [ [ {"foo": "value"}, {"secret": "value"}, {"token": "value"}, ], [ {"foo": "value"}, {"secret": "value"}, {"token": "value"}, ], ] } On Django 3.0 and below: >>> import pprint >>> from django.views.debug import get_safe_settings >>> pprint.pprint(get_safe_settings()["MY_SETTING"]) {'else': [[{'foo': 'value'}, {'secret': 'value'}, {'token': 'value'}], [{'foo': 'value'}, {'secret': 'value'}, {'token': 'value'}]], 'foo': 'value', 'secret': '********************', 'something': [{'foo': 'value'}, {'secret': 'value'}, {'token': 'value'}], 'token': '********************'} On Django 3.1 and up: >>> from django.views.debug import SafeExceptionReporterFilter >>> import pprint >>> pprint.pprint(SafeExceptionReporterFilter().get_safe_settings()["MY_SETTING"]) {'else': [[{'foo': 'value'}, {'secret': 'value'}, {'token': 'value'}], [{'foo': 'value'}, {'secret': 'value'}, {'token': 'value'}]], 'foo': 'value', 'secret': '********************', 'something': [{'foo': 'value'}, {'secret': 'value'}, {'token': 'value'}], 'token': '********************'}

**id 31**
Migration crashes deleting an index_together if there is a unique_together on the same fields Description Happens with Django 1.11.10 Steps to reproduce: 1) Create models with 2 fields, add 2 same fields to unique_together and to index_together 2) Delete index_together -> Fail It will fail at django/db/backends/base/schema.py, line 378, in _delete_composed_index(), ValueError: Found wrong number (2) of constraints for as this one will find two constraints, the _uniq and the _idx one. No way to get out of this... The worst in my case is that happened as I wanted to refactor my code to use the "new" (Dj 1.11) Options.indexes feature. I am actually not deleting the index, just the way it is declared in my code. I think there are 2 different points here: 1) The deletion of index_together should be possible alone or made coherent (migrations side?) with unique_together 2) Moving the declaration of an index should not result in an index re-creation

**id 32**
QuerySet.Delete - inconsistent result when zero objects deleted Description The result format of the QuerySet.Delete method is a tuple: (X, Y) X - is the total amount of deleted objects (including foreign key deleted objects) Y - is a dictionary specifying counters of deleted objects for each specific model (the key is the _meta.label of the model and the value is counter of deleted objects of this model). Example: <class 'tuple'>: (2, {'my_app.FileAccess': 1, 'my_app.File': 1}) When there are zero objects to delete in total - the result is inconsistent: For models with foreign keys - the result will be: <class 'tuple'>: (0, {}) For "simple" models without foreign key - the result will be: <class 'tuple'>: (0, {'my_app.BlockLibrary': 0}) I would expect there will be no difference between the two cases: Either both will have the empty dictionary OR both will have dictionary with model-label keys and zero value.

**id 33**
Add check for fields of UniqueConstraints. Description (last modified by Marnanel Thurman) When a model gains a UniqueConstraint, makemigrations doesn't check that the fields named therein actually exist. This is in contrast to the older unique_together syntax, which raises models.E012 if the fields don't exist. In the attached demonstration, you'll need to uncomment "with_unique_together" in settings.py in order to show that unique_together raises E012.

**id 34**
Union queryset should raise on distinct(). Description (last modified by Sielc Technologies) After using .annotate() on 2 different querysets and then .union() .distinct() will not affect the queryset def setUp(self) -> None: user = self.get_or_create_admin_user() Sample.h.create(user, name="Sam1") Sample.h.create(user, name="Sam2 acid") Sample.h.create(user, name="Sam3") Sample.h.create(user, name="Sam4 acid") Sample.h.create(user, name="Dub") Sample.h.create(user, name="Dub") Sample.h.create(user, name="Dub") self.user = user def test_union_annotated_diff_distinct(self): qs = Sample.objects.filter(user=self.user) qs1 = qs.filter(name='Dub').annotate(rank=Value(0, IntegerField())) qs2 = qs.filter(name='Sam1').annotate(rank=Value(1, IntegerField())) qs = qs1.union(qs2) qs = qs.order_by('name').distinct('name') # THIS DISTINCT DOESN'T WORK self.assertEqual(qs.count(), 2) expected to get wrapped union SELECT DISTINCT ON (siebox_sample.name) * FROM (SELECT ... UNION SELECT ...) AS siebox_sample

**id 35**
Make django.utils.text.slugify() strip dashes and underscores Description (last modified by Elinaldo do Nascimento Monteiro) Bug generation slug Example: from django.utils import text text.slugify("___This is a test ---") output: ___this-is-a-test- Improvement after correction from django.utils import text text.slugify("___This is a test ---") output: this-is-a-test ​PR

**id 36**
Queryset raises NotSupportedError when RHS has filterable=False attribute. Description (last modified by Nicolas Baccelli) I'm migrating my app to django 3.0.7 and I hit a strange behavior using a model class with a field labeled filterable class ProductMetaDataType(models.Model): label = models.CharField(max_length=255, unique=True, blank=False, null=False) filterable = models.BooleanField(default=False, verbose_name=_("filterable")) class Meta: app_label = "adminpricing" verbose_name = _("product meta data type") verbose_name_plural = _("product meta data types") def __str__(self): return self.label class ProductMetaData(models.Model): id = models.BigAutoField(primary_key=True) product = models.ForeignKey( Produit, null=False, blank=False, on_delete=models.CASCADE ) value = models.TextField(null=False, blank=False) marketplace = models.ForeignKey( Plateforme, null=False, blank=False, on_delete=models.CASCADE ) date_created = models.DateTimeField(null=True, default=timezone.now) metadata_type = models.ForeignKey( ProductMetaDataType, null=False, blank=False, on_delete=models.CASCADE ) class Meta: app_label = "adminpricing" verbose_name = _("product meta data") verbose_name_plural = _("product meta datas") Error happened when filtering ProductMetaData with a metadata_type : ProductMetaData.objects.filter(value="Dark Vador", metadata_type=self.brand_metadata) Error traceback : Traceback (most recent call last): File "/backoffice/backoffice/adminpricing/tests/test_pw.py", line 481, in test_checkpolicywarning_by_fields for p in ProductMetaData.objects.filter( File "/usr/local/lib/python3.8/site-packages/django/db/models/manager.py", line 82, in manager_method return getattr(self.get_queryset(), name)(*args, **kwargs) File "/usr/local/lib/python3.8/site-packages/django/db/models/query.py", line 904, in filter return self._filter_or_exclude(False, *args, **kwargs) File "/usr/local/lib/python3.8/site-packages/django/db/models/query.py", line 923, in _filter_or_exclude clone.query.add_q(Q(*args, **kwargs)) File "/usr/local/lib/python3.8/site-packages/django/db/models/sql/query.py", line 1351, in add_q clause, _ = self._add_q(q_object, self.used_aliases) File "/usr/loca ... [truncated]

**id 37**
Self referencing foreign key doesn't correctly order by a relation "_id" field. Description Initially discovered on 2.2.10 but verified still happens on 3.0.6. Given the following models: class OneModel(models.Model): class Meta: ordering = ("-id",) id = models.BigAutoField(primary_key=True) root = models.ForeignKey("OneModel", on_delete=models.CASCADE, null=True) oneval = models.BigIntegerField(null=True) class TwoModel(models.Model): id = models.BigAutoField(primary_key=True) record = models.ForeignKey(OneModel, on_delete=models.CASCADE) twoval = models.BigIntegerField(null=True) The following queryset gives unexpected results and appears to be an incorrect SQL query: qs = TwoModel.objects.filter(record__oneval__in=[1,2,3]) qs = qs.order_by("record__root_id") print(qs.query) SELECT "orion_twomodel"."id", "orion_twomodel"."record_id", "orion_twomodel"."twoval" FROM "orion_twomodel" INNER JOIN "orion_onemodel" ON ("orion_twomodel"."record_id" = "orion_onemodel"."id") LEFT OUTER JOIN "orion_onemodel" T3 ON ("orion_onemodel"."root_id" = T3."id") WHERE "orion_onemodel"."oneval" IN (1, 2, 3) ORDER BY T3."id" DESC The query has an unexpected DESCENDING sort. That appears to come from the default sort order on the OneModel class, but I would expect the order_by() to take prececence. The the query has two JOINS, which is unnecessary. It appears that, since OneModel.root is a foreign key to itself, that is causing it to do the unnecessary extra join. In fact, testing a model where root is a foreign key to a third model doesn't show the problem behavior. Note also that the queryset with order_by("record__root") gives the exact same SQL. This queryset gives correct results and what looks like a pretty optimal SQL: qs = TwoModel.objects.filter(record__oneval__in=[1,2,3]) qs = qs.order_by("record__root__id") print(qs.query) SELECT "orion_twomodel"."id", "orion_twomodel"."record_id", "orion_twomodel"."twoval" FROM "orion_twomodel" INNER JOIN "orion_onemodel" ON ("orion_twomodel"."record_id" = "orion_onemodel"."id") WHERE "orion_onemodel"."oneval" IN (1, 2, 3) ORDER BY "orion_onemodel"."root_id" ASC So is this a potential bug or a misunderstanding on my part? Another queryset ... [truncated]

**id 38**
Add support for item_comments to syndication framework Description Add comments argument to feed.add_item() in syndication.views so that item_comments can be defined directly without having to take the detour via item_extra_kwargs . Additionally, comments is already explicitly mentioned in the feedparser, but not implemented in the view.

**id 39**
limit_choices_to on a ForeignKey can render duplicate options in formfield Description If you pass a Q object as limit_choices_to on a ForeignKey field involving a join, you may end up with duplicate options in your form. See regressiontest in patch for a clear view on the problem.

**id 40**
Decoding an invalid session data crashes. Description (last modified by Matt Hegarty) Hi I recently upgraded my staging server to 3.1. I think that there was an old session which was still active. On browsing to any URL, I get the crash below. It looks similar to ​this issue. I cannot login at all with Chrome - each attempt to access the site results in a crash. Login with Firefox works fine. This is only happening on my Staging site, which is running Gunicorn behind nginx proxy. Internal Server Error: /overview/ Traceback (most recent call last): File "/usr/local/lib/python3.8/site-packages/django/contrib/sessions/backends/base.py", line 215, in _get_session return self._session_cache AttributeError: 'SessionStore' object has no attribute '_session_cache' During handling of the above exception, another exception occurred: Traceback (most recent call last): File "/usr/local/lib/python3.8/site-packages/django/contrib/sessions/backends/base.py", line 118, in decode return signing.loads(session_data, salt=self.key_salt, serializer=self.serializer) File "/usr/local/lib/python3.8/site-packages/django/core/signing.py", line 135, in loads base64d = TimestampSigner(key, salt=salt).unsign(s, max_age=max_age).encode() File "/usr/local/lib/python3.8/site-packages/django/core/signing.py", line 201, in unsign result = super().unsign(value) File "/usr/local/lib/python3.8/site-packages/django/core/signing.py", line 184, in unsign raise BadSignature('Signature "%s" does not match' % sig) django.core.signing.BadSignature: Signature "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx" does not match During handling of the above exception, another exception occurred: Traceback (most recent call last): File "/usr/local/lib/python3.8/site-packages/django/core/handlers/exception.py", line 47, in inner response = get_response(request) File "/usr/local/lib/python3.8/site-packages/django/core/handlers/base.py", line 179, in _get_response response = wrapped_callback(request, *callback_args, **callback_kwargs) File "/usr/local/lib/python3.8/site-packages/django/views/generic/base.py", line 73, in view return self.dispatch(request, *args, **kwargs) File "/usr/local/lib/python3.8/site-packages/dja ... [truncated]

**id 41**
Added model class to app_list context Description (last modified by Raffaele Salmaso) I need to manipulate the app_list in my custom admin view, and the easiest way to get the result is to have access to the model class (currently the dictionary is a serialized model). In addition I would make the _build_app_dict method public, as it is used by the two views index and app_index.

**id 42**
Test runner setup_databases crashes with "TEST": {"MIGRATE": False}. Description I'm trying to upgrade a project from Django 3.0 to Django 3.1 and wanted to try out the new "TEST": {"MIGRATE": False} database setting. Sadly I'm running into an issue immediately when running ./manage.py test. Removing the "TEST": {"MIGRATE": False} line allows the tests to run. So this is not blocking the upgrade for us, but it would be nice if we were able to use the new feature to skip migrations during testing. For reference, this project was recently upgraded from Django 1.4 all the way to 3.0 so there might be some legacy cruft somewhere that triggers this. Here's the trackeback. I'll try to debug this some more. Traceback (most recent call last): File "/usr/local/lib/python3.6/site-packages/django/db/backends/utils.py", line 84, in _execute return self.cursor.execute(sql, params) psycopg2.errors.UndefinedTable: relation "django_admin_log" does not exist LINE 1: ...n_flag", "django_admin_log"."change_message" FROM "django_ad... ^ The above exception was the direct cause of the following exception: Traceback (most recent call last): File "/usr/local/lib/python3.6/site-packages/django/db/models/sql/compiler.py", line 1156, in execute_sql cursor.execute(sql, params) File "/usr/local/lib/python3.6/site-packages/django/db/backends/utils.py", line 66, in execute return self._execute_with_wrappers(sql, params, many=False, executor=self._execute) File "/usr/local/lib/python3.6/site-packages/django/db/backends/utils.py", line 75, in _execute_with_wrappers return executor(sql, params, many, context) File "/usr/local/lib/python3.6/site-packages/django/db/backends/utils.py", line 84, in _execute return self.cursor.execute(sql, params) File "/usr/local/lib/python3.6/site-packages/django/db/utils.py", line 90, in __exit__ raise dj_exc_value.with_traceback(traceback) from exc_value File "/usr/local/lib/python3.6/site-packages/django/db/backends/utils.py", line 84, in _execute return self.cursor.execute(sql, params) django.db.utils.ProgrammingError: relation "django_admin_log" does not exist LINE 1: ...n_flag", "django_admin_log"."change_message" FROM "django_ad... ^ During handling of the  ... [truncated]


Return a JSON object with exactly 20 entries, for ids 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42. Nothing else.
