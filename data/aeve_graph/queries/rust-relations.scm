(use_declaration argument: (scoped_identifier) @import.module)
(use_declaration argument: (scoped_use_list path: (scoped_identifier) @import.module
  list: (use_list (identifier) @import.name)))
(mod_item name: (identifier) @import.module)
(impl_item trait: (type_identifier) @inherit.base type: (type_identifier) @inherit.child)
