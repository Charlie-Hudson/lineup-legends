match = {
    "home_team": "Manchester United",
    "away_team": "Fulham",
    "score": "1-0",
    "stadium": "Old Trafford",

    "starters": [
        "A. Onana",
        "N. Mazraoui",
        "H. Maguire",
        "Lisandro Martínez",
        "Diogo Dalot",
        "Casemiro",
        "K. Mainoo",
        "A. Diallo",
        "M. Mount",
        "M. Rashford",
        "Bruno Fernandes",

        "B. Leno",
        "K. Tete",
        "I. Diop",
        "C. Bassey",
        "A. Robinson",
        "Andreas Pereira",
        "S. Lukić",
        "Adama Traoré",
        "E. Smith Rowe",
        "A. Iwobi",
        "Rodrigo Muniz"
    ],

    "substitutes": [
        "A. Garnacho",
        "J. Zirkzee",
        "M. de Ligt",
        "J. Evans",
        "S. McTominay",
        "C. Eriksen",
        "T. Collyer",
        "Antony",
        "A. Bayındır",

        "T. Cairney",
        "R. Jiménez",
        "H. Wilson",
        "J. Stansfield",
        "H. Reed",
        "S. Benda",
        "Jorge Cuenca",
        "T. Castagne",
        "J. King"
    ]
}

lives = 3
found = []

print()
print(match["home_team"], "vs", match["away_team"])
print(match["score"])
print(match["stadium"])
print()

while lives > 0 and len(found) < 22:

    print("Players found:", len(found), "/22")
    print("Lives:", lives)

    print()
    print("Found so far:")

    for player in found:
        print("✅", player)

    print()

    guess = input("Enter player name: ")

    correct = False

    for player in match["starters"]:

        if guess.lower() in player.lower():

            if player not in found:
                found.append(player)
                print("✅ Correct:", player)
            else:
                print("Already found!")

            correct = True
            break

    if not correct:

        near_miss = False

        for sub in match["substitutes"]:

            if guess.lower() in sub.lower():

                print("🟡 Near Miss")
                print(sub, "was on the bench.")

                near_miss = True
                break

        if not near_miss:
            lives -= 1
            print("❌ Incorrect")

    print()

if len(found) == 22:
    print("🏆 You win!")
else:
    print("💀 Game Over")