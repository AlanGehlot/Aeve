(import_statement (dotted_name) @import.module)
(import_statement (aliased_import (dotted_name) @import.module))
(import_from_statement module_name: (dotted_name) @import.module name: (dotted_name) @import.name)
(import_from_statement module_name: (relative_import) @import.module name: (dotted_name) @import.name)
(class_definition name: (identifier) @inherit.child
  superclasses: (argument_list (identifier) @inherit.base))
