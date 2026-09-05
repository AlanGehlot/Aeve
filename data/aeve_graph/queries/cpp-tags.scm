(function_definition declarator:(function_declarator declarator:(identifier) @name.definition.function)) @definition.function
(class_specifier name:(type_identifier) @name.definition.class) @definition.class
(struct_specifier name:(type_identifier) @name.definition.class) @definition.class
(enum_specifier name:(type_identifier) @name.definition.enum) @definition.enum
(namespace_definition name:(namespace_identifier) @name.definition.module) @definition.module
