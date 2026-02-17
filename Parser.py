"""
Phase II: Syntax-Driven Translation
Recursive-descent parser for the calculator expression language.
Consumes token output from Analyzer.py (Phase I).

Usage:
    python Parser.py <input_file> [output_bracket] [output_csv]

If output files are not specified:
    - bracket output: <base>.bracket
    - symbol table:   <base>.csv
"""

import re
import sys
import csv
import os

# ---------------------------------------------------------------------------
# Re-use tokenizer from Phase I inline (so this file is self-contained)
# ---------------------------------------------------------------------------

TOKEN_PATTERNS = [
    ('REAL',     r'\d+\.\d+([eE][+-]?\d+)?|\d+[eE][+-]?\d+'),
    ('INT',      r'\d+'),
    ('LIST',     r'list'),
    ('GTE',      r'>='),
    ('LTE',      r'<='),
    ('EQ',       r'=='),
    ('NEQ',      r'!='),
    ('INTDIV',   r'//'),
    ('GT',       r'>'),
    ('LT',       r'<'),
    ('PLUS',     r'\+'),
    ('MINUS',    r'-'),
    ('MUL',      r'\*'),
    ('DIV',      r'/'),
    ('POW',      r'\^'),
    ('ASSIGN',   r'='),
    ('LPAREN',   r'\('),
    ('RPAREN',   r'\)'),
    ('LBRACKET', r'\['),
    ('RBRACKET', r'\]'),
    ('VAR',      r'[a-zA-Z][a-zA-Z0-9_]*'),
    ('WHITESPACE', r'[ \t]+'),
    ('ERR',      r'[^\s]'),
]

_master = '|'.join(f'(?P<{n}>{p})' for n, p in TOKEN_PATTERNS)
_token_re = re.compile(_master)


def tokenize_line(line):
    """Return list of (value, type, col) from a source line. col is 1-based."""
    tokens = []
    pos = 0
    while pos < len(line):
        m = _token_re.match(line, pos)
        if m:
            ttype = m.lastgroup
            tval  = m.group()
            col   = pos + 1          # 1-based column
            if ttype != 'WHITESPACE':
                canonical = {
                    'PLUS':     '+',   'MINUS':   '-',   'MUL':    '*',
                    'DIV':      '/',   'INTDIV':  '//',  'POW':    'POW',
                    'GT':       '>',   'GTE':     '>=',  'LT':     '<',
                    'LTE':      '<=',  'EQ':      '==',  'NEQ':    '!=',
                    'ASSIGN':   '=',   'LPAREN': 'LPAREN','RPAREN':'RPAREN',
                    'LBRACKET':'LBRACKET','RBRACKET':'RBRACKET',
                    'LIST':     'list','ERR':     'ERR',
                    'INT':      'INT', 'REAL':    'REAL', 'VAR':   'VAR',
                }.get(ttype, ttype)
                tokens.append((tval, canonical, col))
            pos = m.end()
        else:
            pos += 1
    return tokens


# ---------------------------------------------------------------------------
# Symbol Table
# ---------------------------------------------------------------------------

class SymbolTable:
    def __init__(self):
        self._table = {}   # lexeme -> entry dict

    def record(self, lexeme, line_no, start_pos, length, tok_type, value):
        self._table[lexeme] = {
            'lexeme':     lexeme,
            'line_number': line_no,
            'start_pos':  start_pos,
            'length':     length,
            'type':       tok_type,
            'value':      value,
        }

    def lookup(self, lexeme):
        return self._table.get(lexeme, None)

    def entries(self):
        return list(self._table.values())


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

class ParseError(Exception):
    def __init__(self, message, line_no, pos):
        super().__init__(message)
        self.line_no = line_no
        self.pos     = pos


class Parser:
    """
    Grammar (EBNF, operator precedence encoded via layered rules):

    statement  ::= VAR ASSIGN list_decl
                 | assignment_expr
                 | expr

    list_decl  ::= LIST LBRACKET expr RBRACKET

    assignment_expr ::= VAR ASSIGN expr
                      | VAR LBRACKET expr RBRACKET ASSIGN expr

    expr       ::= cmp_expr

    cmp_expr   ::= add_expr { ( '==' | '!=' | '<' | '<=' | '>' | '>=' ) add_expr }

    add_expr   ::= mul_expr { ( '+' | '-' ) mul_expr }

    mul_expr   ::= pow_expr { ( '*' | '/' | '//' ) pow_expr }

    pow_expr   ::= unary_expr { '^' unary_expr }

    unary_expr ::= '-' unary_expr
                 | primary

    primary    ::= INT | REAL
                 | LPAREN expr RPAREN
                 | VAR LBRACKET expr RBRACKET    (list access)
                 | VAR
    """

    def __init__(self, tokens, line_no, symbol_table):
        self.tokens  = tokens      # list of (value, type, col)
        self.pos     = 0
        self.line_no = line_no
        self.sym     = symbol_table

    # ---- helpers ----

    def peek(self):
        if self.pos < len(self.tokens):
            return self.tokens[self.pos]
        return None

    def peek_type(self):
        t = self.peek()
        return t[1] if t else None

    def consume(self, expected_type=None):
        t = self.peek()
        if t is None:
            col = self.tokens[-1][2] + len(self.tokens[-1][0]) if self.tokens else 1
            raise ParseError(f"Unexpected end of input", self.line_no, col)
        if expected_type and t[1] != expected_type:
            raise ParseError(
                f"Expected {expected_type} but got '{t[0]}'",
                self.line_no, t[2]
            )
        self.pos += 1
        return t

    def at_end(self):
        return self.pos >= len(self.tokens)

    def current_col(self):
        t = self.peek()
        return t[2] if t else (self.tokens[-1][2] + 1 if self.tokens else 1)

    # ---- grammar rules ----

    def parse_statement(self):
        """Top-level parse; returns bracketed string."""
        if not self.tokens:
            raise ParseError("Empty line", self.line_no, 1)

        # Check for error tokens first
        for val, typ, col in self.tokens:
            if typ == 'ERR':
                raise ParseError(f"Invalid character '{val}'", self.line_no, col)

        result = self._statement()
        if not self.at_end():
            t = self.peek()
            raise ParseError(f"Unexpected token '{t[0]}'", self.line_no, t[2])
        return result

    def _statement(self):
        # Look-ahead: VAR ASSIGN list -> list declaration
        # Look-ahead: VAR ASSIGN expr -> assignment
        # Look-ahead: VAR LBRACKET ... RBRACKET ASSIGN -> list element assignment
        # Otherwise: expr

        if self.peek_type() == 'VAR':
            if self.pos + 1 < len(self.tokens):
                next_type = self.tokens[self.pos + 1][1]

                if next_type == '=':
                    # Could be: VAR = list[N]  or  VAR = expr
                    if (self.pos + 2 < len(self.tokens) and
                            self.tokens[self.pos + 2][1] == 'list'):
                        return self._list_decl_stmt()
                    else:
                        return self._var_assign_stmt()

                elif next_type == 'LBRACKET':
                    # Scan ahead to find the matching RBRACKET, then check for '='
                    # to distinguish  VAR[idx] = expr  vs  VAR[idx] + expr
                    depth = 0
                    scan = self.pos + 1
                    while scan < len(self.tokens):
                        tt = self.tokens[scan][1]
                        if tt == 'LBRACKET':
                            depth += 1
                        elif tt == 'RBRACKET':
                            depth -= 1
                            if depth == 0:
                                # Next token after the closing bracket
                                after = scan + 1
                                if (after < len(self.tokens) and
                                        self.tokens[after][1] == '='):
                                    return self._list_elem_assign_stmt()
                                break
                        scan += 1

        # Fall through to expr
        return self._expr()

    def _list_decl_stmt(self):
        """VAR = list [ expr ]"""
        var_tok = self.consume('VAR')
        name    = var_tok[0]
        col     = var_tok[2]

        self.consume('=')
        self.consume('list')
        self.consume('LBRACKET')
        size_node = self._expr()
        self.consume('RBRACKET')

        # Evaluate size for validation (must be positive integer literal)
        size_val = self._eval_node(size_node)
        if size_val is None or (isinstance(size_val, (int, float)) and size_val <= 0):
            raise ParseError(
                f"List size must be a positive integer",
                self.line_no, col
            )
        size_int = int(size_val)

        # Record in symbol table
        self.sym.record(name, self.line_no, col, len(name), 'list',
                        [0] * size_int)

        bracket = f"({name} = (list[({size_node})]))"
        return bracket

    def _var_assign_stmt(self):
        """VAR = expr"""
        var_tok = self.consume('VAR')
        name    = var_tok[0]
        col     = var_tok[2]
        self.consume('=')
        rhs = self._expr()

        # Check if RHS references undefined variables (done in _expr already)
        val = self._eval_node(rhs)

        # Determine type based on actual value
        if isinstance(val, float) and not val.is_integer():
            tok_type = 'REAL'
        elif isinstance(val, float) and val.is_integer():
            tok_type = 'INT'
            val = int(val)
        elif isinstance(val, int):
            tok_type = 'INT'
        else:
            tok_type = 'INT'  # unknown, default
        self.sym.record(name, self.line_no, col, len(name), tok_type, val)

        return f"({name}={rhs})"

    def _list_elem_assign_stmt(self):
        """VAR [ expr ] = expr"""
        var_tok = self.consume('VAR')
        name    = var_tok[0]
        col     = var_tok[2]

        # Variable must exist as a list
        entry = self.sym.lookup(name)
        if entry is None:
            raise ParseError(
                f"Undefined variable {name}",
                self.line_no, col
            )
        if entry['type'] != 'list':
            raise ParseError(
                f"'{name}' is not a list",
                self.line_no, col
            )

        self.consume('LBRACKET')
        idx_node = self._expr()
        self.consume('RBRACKET')
        self.consume('=')
        rhs = self._expr()

        idx_val = self._eval_node(idx_node)
        rhs_val = self._eval_node(rhs)
        arr = entry['value']

        if idx_val is None or not (0 <= int(idx_val) < len(arr)):
            raise ParseError(
                f"IndexOutOfRange for '{name}'",
                self.line_no, col
            )
        arr[int(idx_val)] = int(rhs_val) if rhs_val is not None else 0
        self.sym.record(name, self.line_no, col, len(name), 'list', arr)

        return f"(({name}[({idx_node})])={rhs})"

    def _expr(self):
        return self._cmp_expr()

    def _cmp_expr(self):
        left = self._add_expr()
        cmp_ops = {'==', '!=', '<', '<=', '>', '>='}
        while self.peek_type() in cmp_ops:
            op_tok = self.consume()
            op     = op_tok[0]
            right  = self._add_expr()
            left   = f"({left}{op}{right})"
        return left

    def _add_expr(self):
        left = self._mul_expr()
        while self.peek_type() in ('+', '-'):
            op_tok = self.consume()
            op     = op_tok[0]
            right  = self._mul_expr()
            left   = f"({left}{op}{right})"
        return left

    def _mul_expr(self):
        left = self._pow_expr()
        while self.peek_type() in ('*', '/', '//'):
            op_tok = self.consume()
            op     = op_tok[0]
            right  = self._pow_expr()
            left   = f"({left}{op}{right})"
        return left

    def _pow_expr(self):
        base = self._unary_expr()
        if self.peek_type() == 'POW':
            op_tok = self.consume()
            exp    = self._pow_expr()   # right-associative
            return f"({base}^{exp})"
        return base

    def _unary_expr(self):
        if self.peek_type() == '-':
            op_tok = self.consume()
            operand = self._unary_expr()
            return f"(-{operand})"
        return self._primary()

    def _primary(self):
        t = self.peek()
        if t is None:
            raise ParseError("Unexpected end of expression", self.line_no,
                             self.tokens[-1][2] + 1 if self.tokens else 1)

        val, typ, col = t

        if typ == 'INT':
            self.consume()
            return val

        if typ == 'REAL':
            self.consume()
            return val

        if typ == 'LPAREN':
            self.consume()
            inner = self._expr()
            self.consume('RPAREN')
            return f"({inner})"

        if typ == 'VAR':
            self.consume()
            # List element access?
            if self.peek_type() == 'LBRACKET':
                self.consume('LBRACKET')
                idx_node = self._expr()
                self.consume('RBRACKET')

                # Check variable exists and is a list
                entry = self.sym.lookup(val)
                if entry is None:
                    raise ParseError(
                        f"Undefined variable {val}",
                        self.line_no, col
                    )
                if entry['type'] != 'list':
                    raise ParseError(
                        f"'{val}' is not a list",
                        self.line_no, col
                    )
                idx_val = self._eval_node(idx_node)
                arr = entry['value']
                if idx_val is None or not (0 <= int(idx_val) < len(arr)):
                    raise ParseError(
                        f"IndexOutOfRange for '{val}'",
                        self.line_no, col
                    )
                # Record access in symbol table (update line number)
                self.sym.record(val, self.line_no, col, len(val), entry['type'], arr)
                return f"({val}[({idx_node})])"

            else:
                # Plain variable
                entry = self.sym.lookup(val)
                if entry is None:
                    raise ParseError(
                        f"Undefined variable {val}",
                        self.line_no, col
                    )
                # Update line/pos in symbol table
                self.sym.record(val, self.line_no, col, len(val),
                                entry['type'], entry['value'])
                return val

        raise ParseError(f"Unexpected token '{val}'", self.line_no, col)

    # ---- evaluator for computing actual values (for sym table + index checks) ----

    def _eval_node(self, node_str):
        """
        Try to evaluate a bracketed node string to a numeric value.
        Returns None if it can't be determined.
        """
        s = node_str.strip()
        # Direct integer literal
        try:
            return int(s)
        except ValueError:
            pass
        # Direct float literal (including scientific notation)
        try:
            return float(s)
        except ValueError:
            pass
        # Plain variable name
        entry = self.sym.lookup(s)
        if entry and entry['type'] in ('INT', 'REAL') and entry['value'] is not None:
            return entry['value']
        # Bracketed expression: (inner)
        if s.startswith('(') and s.endswith(')'):
            inner = s[1:-1]
            # Try to find the top-level operator by scanning
            return self._eval_inner(inner)
        return None

    def _eval_inner(self, s):
        """Evaluate the inner string of a bracketed expression."""
        s = s.strip()
        # Try as number first
        try:
            return int(s)
        except ValueError:
            pass
        try:
            return float(s)
        except ValueError:
            pass
        # Plain variable
        entry = self.sym.lookup(s)
        if entry and entry['type'] in ('INT', 'REAL') and entry['value'] is not None:
            return entry['value']
        # Unary minus: -operand
        if s.startswith('-') and not s[1:2] in ('', ):
            val = self._eval_node(s[1:])
            return -val if val is not None else None
        # Bracketed
        if s.startswith('(') and s.endswith(')'):
            return self._eval_node(s)
        # Binary op: find top-level operator
        for ops, func in [
            (['==', '!=', '<=', '>=', '<', '>'],
             lambda a, b, op: int(eval(f'{a}{op}{b}'))),
            (['+', '-'],
             lambda a, b, op: (a + b) if op == '+' else (a - b)),
            (['*', '//', '/'],
             lambda a, b, op: (a * b) if op == '*' else
                               (int(a) // int(b)) if op == '//' else (a / b)),
            (['^'],
             lambda a, b, op: a ** b),
        ]:
            result = self._find_binary_op(s, ops, func)
            if result is not None:
                return result
        return None

    def _find_binary_op(self, s, ops, func):
        """Scan s right-to-left for top-level binary operator, return computed value."""
        depth = 0
        for i in range(len(s) - 1, -1, -1):
            c = s[i]
            if c in ')]':
                depth += 1
            elif c in '([':
                depth -= 1
            elif depth == 0:
                for op in ops:
                    if s[i:i+len(op)] == op:
                        left_str  = s[:i].strip()
                        right_str = s[i+len(op):].strip()
                        lv = self._eval_node(left_str) if left_str else None
                        rv = self._eval_node(right_str) if right_str else None
                        if lv is not None and rv is not None:
                            try:
                                return func(lv, rv, op)
                            except Exception:
                                return None
        return None


# ---------------------------------------------------------------------------
# Main driver
# ---------------------------------------------------------------------------

def process_file(input_path, bracket_path, csv_path):
    symbol_table = SymbolTable()
    bracket_lines = []

    with open(input_path, 'r') as f:
        source_lines = f.readlines()

    for line_no, raw_line in enumerate(source_lines, start=1):
        line = raw_line.rstrip('\r\n')

        if not line.strip():
            bracket_lines.append('')
            continue

        tokens = tokenize_line(line)

        # Filter out ERR tokens and report immediately
        err_tokens = [(v, t, c) for v, t, c in tokens if t == 'ERR']
        if err_tokens:
            ev, et, ec = err_tokens[0]
            bracket_lines.append(
                f"SyntaxError at line {line_no}, pos {ec}"
            )
            continue

        try:
            parser = Parser(tokens, line_no, symbol_table)
            result = parser.parse_statement()
            bracket_lines.append(result)
        except ParseError as e:
            # Distinguish error types for nicer messages
            msg = str(e)
            if msg.startswith("Undefined variable"):
                var_name = msg.split()[-1]
                # find col of that var
                col = e.pos
                bracket_lines.append(
                    f"Undefined variable {var_name} at line {line_no}, pos {col}"
                )
            elif "IndexOutOfRange" in msg:
                bracket_lines.append(
                    f"IndexOutOfRange at line {line_no}, pos {e.pos}"
                )
            elif "List size" in msg:
                bracket_lines.append(
                    f"InvalidListSize at line {line_no}, pos {e.pos}"
                )
            else:
                bracket_lines.append(
                    f"SyntaxError at line {line_no}, pos {e.pos}"
                )
        except Exception as e:
            bracket_lines.append(
                f"SyntaxError at line {line_no}, pos 1"
            )

    # Write bracket output
    with open(bracket_path, 'w') as f:
        for bl in bracket_lines:
            f.write(bl + '\n')

    # Write symbol table CSV
    with open(csv_path, 'w', newline='') as f:
        writer = csv.writer(f)
        for entry in symbol_table.entries():
            val = entry['value']
            if isinstance(val, list):
                val_str = str(val)
            elif val is None:
                val_str = ''
            else:
                val_str = str(val)
            writer.writerow([
                entry['lexeme'],
                entry['line_number'],
                entry['start_pos'],
                entry['length'],
                entry['type'],
                val_str,
            ])

    return bracket_lines, symbol_table


def main():
    if len(sys.argv) < 2:
        print("Usage: python Parser.py <input_file> [output_bracket] [output_csv]")
        sys.exit(1)

    input_file = sys.argv[1]
    base = input_file.rsplit('.', 1)[0]

    bracket_file = sys.argv[2] if len(sys.argv) >= 3 else base + '.bracket'
    csv_file     = sys.argv[3] if len(sys.argv) >= 4 else base + '.csv'

    if not os.path.exists(input_file):
        print(f"Error: File '{input_file}' not found.")
        sys.exit(1)

    bracket_lines, sym_table = process_file(input_file, bracket_file, csv_file)

    print(f"Parsing complete.")
    print(f"  Bracket output -> {bracket_file}")
    print(f"  Symbol table   -> {csv_file}")
    print()
    print("=== Bracket Output ===")
    for line in bracket_lines:
        print(line)
    print()
    print("=== Symbol Table ===")
    print("lexeme,line_number,start_pos,length,type,value")
    for e in sym_table.entries():
        val = e['value']
        val_str = str(val) if val is not None else ''
        print(f"{e['lexeme']},{e['line_number']},{e['start_pos']},{e['length']},{e['type']},{val_str}")


if __name__ == '__main__':
    main()
