(preproc_include path: (string_literal (string_content) @import.module))
(preproc_include path: (system_lib_string) @import.module)
(class_specifier name: (type_identifier) @inherit.child
  (base_class_clause (type_identifier) @inherit.base))
(struct_specifier name: (type_identifier) @inherit.child
  (base_class_clause (type_identifier) @inherit.base))
