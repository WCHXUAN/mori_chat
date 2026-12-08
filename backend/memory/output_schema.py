"""Request-local candidate indices; persistent IDs never enter comparison output."""

RELATIONS = ('independent', 'duplicate', 'correction', 'update', 'conflict')


def _object(properties, required):
    return {'type': 'object', 'properties': properties,
            'required': required, 'additionalProperties': False}


def _index(count):
    # An empty list has no usable index. maxItems=0 constrains its parent.
    return {'type': 'integer', **({'enum': list(range(count))} if count else {'minimum': 0})}


def memory_response_format(candidate_count, source_count, *, evaluate=True):
    """Native JSON schema when supported, with local semantic checks in all modes.

    Non-strict mode keeps compatibility with optional replacement fields and
    providers with limited schema support. Conditional completeness and unique
    indices are enforced in Python, not assumed from the provider.
    """
    string = {'type': 'string'}
    comparison = _object({
        'index': _index(candidate_count),
        'relation': {'type': 'string', 'enum': list(RELATIONS)},
        'reason': string,
        'source_index': _index(source_count),
        'quote': string,
    }, ['index', 'relation'])
    properties = {
        'comparisons': {'type': 'array', 'items': comparison,
                        'maxItems': candidate_count,
                        'minItems': 0 if evaluate else candidate_count},
        'question': string,
    }
    required = ['comparisons', 'question']
    if evaluate:
        properties.update(supported={'type': 'boolean'}, reason=string,
                          evidence={'type': 'array', 'items': _object({
                              'source_index': _index(source_count), 'quote': string,
                          }, ['source_index', 'quote'])})
        required += ['supported', 'reason', 'evidence']
    return {'type': 'json_schema', 'json_schema': {
        'name': 'memory_evaluation' if evaluate else 'memory_comparison',
        'strict': False, 'schema': _object(properties, required),
    }}
