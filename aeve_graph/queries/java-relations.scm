(import_declaration (scoped_identifier) @import.module)
(class_declaration name: (identifier) @inherit.child
  superclass: (superclass (type_identifier) @inherit.base))
(class_declaration name: (identifier) @inherit.child
  interfaces: (super_interfaces (type_list (type_identifier) @inherit.base)))
