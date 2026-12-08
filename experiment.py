from app import distance_m, DUPLICATE_RADIUS_M

# Each report: (id, category, typed place name, latitude, longitude, real_problem_id)
# real_problem_id is the answer key: reports with the same id are the SAME real problem.
reports = [
    # Same pothole, typed differently, GPS within about 10 m (should merge)
    (1,  "Pothole",       "Anna Nagar",            13.08500, 80.21000, "P1"),
    (2,  "Pothole",       "Anna Nagar 2nd Street", 13.08505, 80.21004, "P1"),
    # Same streetlight, typed differently
    (3,  "Streetlight",   "Adyar Signal",          13.00670, 80.25720, "S1"),
    (4,  "Streetlight",   "Adyar Junction",        13.00674, 80.25724, "S1"),
    # Same garbage heap, typed differently
    (5,  "Garbage",       "T Nagar Market",        13.04180, 80.23380, "G1"),
    (6,  "Garbage",       "Market Road, T Nagar",  13.04190, 80.23390, "G1"),
    # Same water leak, typed differently
    (7,  "Water Leakage", "Velachery Main Road",   12.97900, 80.22100, "W1"),
    (8,  "Water Leakage", "Velachery",             12.97905, 80.22106, "W1"),
    # Same pothole, typed identically (both methods should merge)
    (9,  "Pothole",       "Mount Road",            13.06000, 80.27000, "P2"),
    (10, "Pothole",       "Mount Road",            13.06004, 80.27003, "P2"),
    # DIFFERENT potholes, same typed street, about 300 m apart (should NOT merge)
    (11, "Pothole",       "Anna Salai",            13.05000, 80.25000, "P3"),
    (12, "Pothole",       "Anna Salai",            13.05270, 80.25000, "P4"),
    # DIFFERENT streetlights, same typed street, about 200 m apart
    (13, "Streetlight",   "Gandhi Road",           13.01000, 80.20000, "S2"),
    (14, "Streetlight",   "Gandhi Road",           13.01180, 80.20000, "S3"),
    # DIFFERENT garbage heaps, same typed street, about 400 m apart
    (15, "Garbage",       "Beach Road",            13.03000, 80.28000, "G2"),
    (16, "Garbage",       "Beach Road",            13.03360, 80.28000, "G3"),
]


def text_match(a, b):
    return a[1] == b[1] and a[2].strip().lower() == b[2].strip().lower()


def geo_match(a, b):
    if a[1] != b[1]:
        return False
    return distance_m(a[3], a[4], b[3], b[4]) <= DUPLICATE_RADIUS_M[a[1]]


def evaluate(name, matcher):
    caught = wrong = missed = true_dups = 0
    for i in range(len(reports)):
        for j in range(i + 1, len(reports)):
            a, b = reports[i], reports[j]
            same_problem = a[5] == b[5]
            predicted = matcher(a, b)
            if same_problem:
                true_dups += 1
                if predicted:
                    caught += 1
                else:
                    missed += 1
            elif predicted:
                wrong += 1
    print(f"{name:15} caught {caught}/{true_dups}   wrong merges {wrong}   missed {missed}")


print(f"Reports: {len(reports)}")
evaluate("Text matching", text_match)
evaluate("Geo matching", geo_match)