(import_header (identifier) @import.module)
(class_declaration (type_identifier) @inherit.child
  (delegation_specifier (constructor_invocation (user_type (type_identifier) @inherit.base))))
(class_declaration (type_identifier) @inherit.child
  (delegation_specifier (user_type (type_identifier) @inherit.base)))
