module signed_max (
    input  wire [7:0] a,
    input  wire [7:0] b,
    output wire [7:0] max
);
    assign max = (a > b) ? a : b;
endmodule
