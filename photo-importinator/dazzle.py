#!/usr/bin/python
##########################################################################
# Photo Importinator III: This Time It's Python For Some Reason
##########################################################################
# (c) 2024,2025,2026 Rose Midford.
# Distributed under the MIT license. See the LICENSE file in parent folder
# for the full license terms.
from unittest import case

import rich.emoji
from enum import Enum

import sys
from pathlib import Path
from rich import print
from rich.console import Console
from rich.panel import Panel
from rich.text import Text
import wcwidth

console = Console()

def endazzle_terminal():
    """Initialise terminal window so that it can accept "fancy" output."""
    # Not really needed much these days. If rich needs more initialisation stuff,
    # it should go here.
    pass

class Emoji(Enum):
    SUCCESS = 0
    WARNING = 1
    SKIP = 2
    MOVE = 3
    CONVERT = 4
    CLOUD = 5
    def __str__(self) -> str:
        match self:
            case self.SUCCESS:
                return wcwidth.ljust(rich.emoji.Emoji.replace(":white_check_mark-emoji:"),2,' ')
            case self.WARNING:
                return wcwidth.ljust(rich.emoji.Emoji.replace(":warning-emoji:"),2,' ')
            case self.SKIP:
                return wcwidth.ljust(rich.emoji.Emoji.replace(":cross_mark_button-emoji:"),2,' ')
            case self.MOVE:
                return wcwidth.ljust(rich.emoji.Emoji.replace(":right_arrow:"),2,' ')
            case self.CONVERT:
                return wcwidth.ljust(rich.emoji.Emoji.replace(":gear-emoji:"),2,' ')
            case self.CLOUD:
                return wcwidth.ljust(rich.emoji.Emoji.replace(":cloud-emoji:"),2,' ')
            case _:
                raise ValueError("Unknown emoji")

def print_separator_line():
    console.rule('',style='cyan')

def print_boxed_text(message:str):
    """Prints text inside a box."""
    print(Panel(Text.styled(message,style='bright_red',justify='center'),border_style='cyan'))

def success(message:str):
    """Prints out a message about successful operation."""
    print(f"{Emoji.SUCCESS} [bright_white]{message}[/bright_white]")
def skip_warn(message:str):
    """Prints a skip warning message.
    It is preceded by a skip icon emoji and displayed in bold."""
    print(f"{Emoji.SKIP} [bright_white]{message}[/bright_white]")
def warn(message:str):
    """Prints a warning message.
    It is preceded by an warning emoji and displayed in yellow."""
    print(f"{Emoji.WARNING} [yellow]{message}[/yellow]")
def die(message:str, errcode: int | None = 1):
    """Prints an error message. The message is preceded by a warning
    emoji and displayed in bright red.
    If error code is not None, exits program with specified error code."""
    print(f"{Emoji.WARNING} [bright_red]{message}[/bright_red]")
    if errcode is not None:
        sys.exit(errcode)

def move_msg(source:Path,destination:Path):
    print(f"{source} {Emoji.MOVE} {destination}")
def convert_msg(source:Path,destination:Path):
    print(f"[{Emoji.CONVERT} [bright_green]Convert[/bright_green]] {source} {Emoji.MOVE} {destination}")

def test_dazzle():
    """Show a demonstration of all dazzle module features."""
    # To run:
    #    python -c 'import dazzle; dazzle.test_dazzle()'

    print("Emoji:")
    for emoji in Emoji:
        print(f" - {emoji.name.capitalize()}: {emoji}")

    print("\nBoxed text:")
    print_boxed_text("BOXED TEXT")

    print("\nSeparator line:")
    print_separator_line()

    print("\nSuccess:")
    success("Operation succeeded")

    print("\nSkip warn:")
    skip_warn("Skip warning message")

    print("\nWarning message:")
    warn("Warning message")

    print("\nFatal error:")
    die("Fatal error",None)

    print("\nMove:")
    move_msg(Path("dazzle.py"),Path("dazzle.py"))

    print("\nConversion:")
    convert_msg(Path("dazzle.py"),Path("dazzle.py"))
