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

# The directories of psf/requests  (name, then how many Python files it holds)
  docs  (1)
  docs/_themes  (1)
  requests  (17)
  requests/packages  (1)
  requests/packages/chardet  (35)
  requests/packages/chardet2  (36)
  requests/packages/oauthlib  (2)
  requests/packages/oauthlib/oauth1  (1)
  requests/packages/oauthlib/oauth1/rfc5849  (4)
  requests/packages/oauthlib/oauth2  (1)
  requests/packages/oauthlib/oauth2/draft25  (4)
  requests/packages/urllib3  (9)
  requests/packages/urllib3/contrib  (2)
  requests/packages/urllib3/packages  (3)
  requests/packages/urllib3/packages/ssl_match_hostname  (1)

# The reports

**id 127**
`Session.resolve_redirects` copies the original request for all subsequent requests, can cause incorrect method selection Consider the following redirection chain: ``` POST /do_something HTTP/1.1 Host: server.example.com ... HTTP/1.1 303 See Other Location: /new_thing_1513 GET /new_thing_1513 Host: server.example.com ... HTTP/1.1 307 Temporary Redirect Location: //failover.example.com/new_thing_1513 ``` The intermediate 303 See Other has caused the POST to be converted to a GET. The subsequent 307 should preserve the GET. However, because `Session.resolve_redirects` starts each iteration by copying the _original_ request object, Requests will issue a POST!

**id 128**
method = builtin_str(method) problem In requests/sessions.py is a command: method = builtin_str(method) Converts method from b’GET’ to "b'GET’" Which is the literal string, no longer a binary string. When requests tries to use the method "b'GET’”, it gets a 404 Not Found response. I am using python3.4 and python-neutronclient (2.3.9) with requests (2.4.3). neutronclient is broken because it uses this "args = utils.safe_encode_list(args)" command which converts all the values to binary string, including method. I'm not sure if this is a bug with neutronclient or a bug with requests, but I'm starting here. Seems if requests handled the method value being a binary string, we wouldn't have any problem. Also, I tried in python2.6 and this bug doesn't exist there. Some difference between 2.6 and 3.4 makes this not work right.

**id 129**
urllib3 exceptions passing through requests API I don't know if it's a design goal of requests to hide urllib3's exceptions and wrap them around requests.exceptions types. (If it's not IMHO it should be, but that's another discussion) If it is, I have at least two of them passing through that I have to catch in addition to requests' exceptions. They are requests.packages.urllib3.exceptions.DecodeError and requests.packages.urllib3.exceptions.TimeoutError (this one I get when a proxy timeouts) Thanks!

**id 130**
Uncertain about content/text vs iter_content(decode_unicode=True/False) When requesting an application/json document, I'm seeing `next(r.iter_content(16*1024, decode_unicode=True))` returning bytes, whereas `r.text` returns unicode. My understanding was that both should return a unicode object. In essence, I thought "iter_content" was equivalent to "iter_text" when decode_unicode was True. Have I misunderstood something? I can provide an example if needed. For reference, I'm using python 3.5.1 and requests 2.10.0. Thanks!

**id 131**
Allow lists in the dict values of the hooks argument Currently the Request class has a .register_hook() method but it parses the dictionary it expects from it's hooks argument weirdly: the argument can only specify one hook function per hook. If you pass in a list of hook functions per hook the code in Request.**init**() will wrap the list in a list which then fails when the hooks are consumed (since a list is not callable). This is especially annoying since you can not use multiple hooks from a session. The only way to get multiple hooks now is to create the request object without sending it, then call .register_hook() multiple times and then finally call .send(). This would all be much easier if Request.**init**() parsed the hooks parameter in a way that it accepts lists as it's values.


Return a JSON object with exactly 5 entries, for ids 127, 128, 129, 130, 131. Nothing else.
