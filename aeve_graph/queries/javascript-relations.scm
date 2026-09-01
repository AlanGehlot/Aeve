(import_statement
  (import_clause (named_imports (import_specifier name: (identifier) @import.name)))
  source: (string (string_fragment) @import.module))
(import_statement source: (string (string_fragment) @import.module))
((call_expression function: (identifier) @_req
   arguments: (arguments (string (string_fragment) @import.module)))
 (#eq? @_req "require"))
(class_declaration name: (identifier) @inherit.child (class_heritage (identifier) @inherit.base))
