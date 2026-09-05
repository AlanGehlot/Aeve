(function_declaration name:(identifier) @name.definition.function) @definition.function
(class_declaration name:(identifier) @name.definition.class) @definition.class
(method_definition name:(property_identifier) @name.definition.method) @definition.method
(variable_declarator name:(identifier) @name.definition.constant value:[(arrow_function)(function_expression)]) @definition.function
